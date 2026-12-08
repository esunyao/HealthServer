"""Validated MCP context contracts, result decoding, and model-facing sanitization."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from langchain_core.messages import ToolMessage
from mcp.types import CallToolResult
from pydantic import AnyUrl, BaseModel, ConfigDict, Field, ValidationError, model_validator

from ...observability.redaction import (
    URL_PATTERN,
    is_sensitive_key as is_secret_key,
    normalize_key,
)

MAX_CONTEXT_CHARS = 64 * 1024

_MCP_SENSITIVE_KEYS = frozenset(
    normalize_key(key)
    for key in (
        "access_token",
        "attempt_id",
        "authorization",
        "capture_session_id",
        "image_urls",
        "meal_id",
        "presigned_url",
        "subject_id",
        "task_id",
        "token",
        "trace_id",
        "url",
        "user_id",
    )
)


class McpSetupError(RuntimeError):
    """The configured HealthMind MCP or OAuth client could not be initialized."""

    def __init__(self, message: str, *, stage: str = "mcp") -> None:
        super().__init__(message)
        self.stage = stage


class ConfirmedCaptureImage(BaseModel):
    """One authorized capture image from HealthMind's response contract."""

    model_config = ConfigDict(extra="forbid")

    content_type: str
    content_length: int = Field(ge=1)
    captured_at: datetime | None = None
    url: AnyUrl
    expires_in_seconds: int = Field(ge=1)
    image_id: int | None = Field(None, strict=True, ge=1)
    upload_round: int | None = Field(None, strict=True, ge=1)
    ai_detected_stage: Literal["before_meal", "after_meal", "unclear"] | None = None


class ExistingItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: int = Field(strict=True, ge=1)
    display_name: str = Field(min_length=1, max_length=150)
    serving_weight_g: float = Field(strict=True, gt=0, allow_inf_nan=False)


class CaptureContext(BaseModel):
    """Validated capture-context contract consumed by the meal runner."""

    model_config = ConfigDict(extra="forbid")

    capture_session_id: UUID
    meal_id: int
    meal_type: str
    consumed_at: datetime
    timezone: str
    notes: str | None = Field(default=None, max_length=1000)
    image_urls: list[ConfirmedCaptureImage] = Field(min_length=1, max_length=10)
    analysis_mode: Literal["full_analysis", "portion_refinement"] = "full_analysis"
    existing_items: list[ExistingItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_version(self) -> CaptureContext:
        metadata = {"image_id", "upload_round", "ai_detected_stage"}
        if not ({"analysis_mode", "existing_items"} & self.model_fields_set
                or any(metadata & i.model_fields_set for i in self.image_urls)):
            return self
        if not {"analysis_mode", "existing_items"} <= self.model_fields_set or any(
            not metadata <= i.model_fields_set or i.image_id is None or i.upload_round is None
            for i in self.image_urls
        ):
            raise ValueError("Incomplete capture context v1.2")
        if ((self.analysis_mode == "portion_refinement") != bool(self.existing_items)
                or len({i.item_id for i in self.existing_items}) != len(self.existing_items)
                or len({i.image_id for i in self.image_urls}) != len(self.image_urls)):
            raise ValueError("Invalid capture context identifiers or mode")
        return self


@dataclass(frozen=True)
class DecodedContext:
    """Sanitized JSON for model consumption alongside raw and typed payloads."""

    safe_json: str
    raw_payload: dict[str, Any]
    capture_context: CaptureContext | None = None


def parse_capture_context(payload: dict[str, Any]) -> CaptureContext:
    try:
        return CaptureContext.model_validate(payload)
    except ValidationError as exception:
        raise McpSetupError(
            "HealthMind MCP capture context does not match the local contract",
            stage="capture_context",
        ) from exception


def parse_mcp_result(result: Any) -> Any:
    """Decode structured or JSON-text content from MCP SDK or LangChain tool envelopes."""
    if getattr(result, "isError", False) or (
        isinstance(result, dict) and result.get("isError")
    ):
        raise McpSetupError(
            "HealthMind MCP tool returned an error", stage="parse_context"
        )
    if isinstance(result, CallToolResult):
        if isinstance(result.structuredContent, dict):
            return result.structuredContent
        return parse_mcp_result(result.content)
    if isinstance(result, ToolMessage):
        artifact = result.artifact
        if isinstance(artifact, dict) and isinstance(
            artifact.get("structured_content"), dict
        ):
            return artifact["structured_content"]
        return parse_mcp_result(result.content)
    if isinstance(result, tuple) and len(result) == 2:
        content, artifact = result
        if isinstance(artifact, dict) and isinstance(
            artifact.get("structured_content"), dict
        ):
            return artifact["structured_content"]
        return parse_mcp_result(content)
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    if isinstance(result, dict):
        if "structuredContent" in result:
            return result["structuredContent"]
        if "content" in result:
            return parse_mcp_result(result["content"])
        return result
    if isinstance(result, list):
        texts = [
            item.get("text") if isinstance(item, dict) else getattr(item, "text", None)
            for item in result
            if (isinstance(item, dict) and item.get("type") == "text")
            or getattr(item, "type", None) == "text"
        ]
        if len(texts) == 1 and isinstance(texts[0], str):
            return parse_mcp_result(texts[0])
        if texts:
            return parse_mcp_result("\n".join(texts))
        raise McpSetupError(
            "HealthMind MCP returned no JSON text", stage="parse_context"
        )
    if isinstance(result, str):
        try:
            return json.loads(result)
        except json.JSONDecodeError as exception:
            raise McpSetupError(
                "HealthMind MCP returned invalid JSON", stage="parse_context"
            ) from exception
    raise McpSetupError(
        "HealthMind MCP returned an unsupported response", stage="parse_context"
    )


def is_sensitive_context_key(key: Any) -> bool:
    normalized = normalize_key(key)
    return (
        normalized in _MCP_SENSITIVE_KEYS
        or is_secret_key(key)
        or normalized.endswith(("url", "urls", "uri", "uris"))
    )


def sanitize_context_payload(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: sanitize_context_payload(item)
            for key, item in value.items()
            if not is_sensitive_context_key(key)
        }
    if isinstance(value, list):
        return [sanitize_context_payload(item) for item in value]
    if isinstance(value, str):
        return URL_PATTERN.sub("[URL removed]", value)
    return value


def decode_context_payload(result: Any, *, capture: bool) -> DecodedContext:
    stage = "capture_context" if capture else "nutrition_context"
    payload = parse_mcp_result(result)
    if not isinstance(payload, dict):
        raise McpSetupError("HealthMind MCP context must be a JSON object", stage=stage)
    capture_context = parse_capture_context(payload) if capture else None
    images = payload.get("image_urls")
    image_count = len(images) if isinstance(images, list) else 0
    safe_payload = sanitize_context_payload(payload)
    if capture:
        safe_payload["confirmed_image_count"] = image_count
        if capture_context.image_urls[0].image_id is not None:
            safe_payload["images_in_message_order"] = [
                image.model_dump(include={"image_id", "upload_round", "ai_detected_stage"})
                for image in capture_context.image_urls
            ]
    serialized = json.dumps(safe_payload, ensure_ascii=False, separators=(",", ":"))
    if len(serialized) > MAX_CONTEXT_CHARS:
        raise McpSetupError(
            "HealthMind MCP context exceeded the safe response size", stage=stage
        )
    return DecodedContext(
        safe_json=serialized,
        raw_payload=payload,
        capture_context=capture_context,
    )
