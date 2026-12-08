"""Run one authorized meal attempt through the LangChain agent."""

from __future__ import annotations

import json
import time
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable
from uuid import UUID

from pydantic import ValidationError

from ..config import MealSettings, load_meal_settings
from ..execution.ports import MealRunner
from ..integrations.mcp import (
    CaptureContext,
    McpSetupError,
    connect_healthmind_mcp,
    parse_capture_context,
)
from ..integrations.media import CapturedImage, ImageInputError, load_captured_images
from ..integrations.model import build_meal_model
from ..observability import (
    DebugTraceCallback,
    DebugTracer,
    log_context,
    log_event,
    log_exception,
    render_exception,
)
from .agent import REQUIRED_CONTEXT_TOOLS, build_meal_agent
from .contract import MealAnalysis, NeedsReview, parse_meal_result, result_dict
from .input import build_meal_user_message, extract_final_text
from .prompt import REFINEMENT_PROMPT, STAGES_PROMPT, build_system_prompt
from .refinement import RefinementResult, check_images, refine

_RECURSION_LIMIT = 12


def normalize_portions(result: MealAnalysis | NeedsReview) -> MealAnalysis | NeedsReview:
    if isinstance(result, NeedsReview):
        return result
    if result.portion_basis == "before_after" and all(i.leftover_weight_grams is None for i in result.items):
        result.portion_basis = "before_only"
    for item in result.items:
        if result.portion_basis == "before_only":
            item.leftover_weight_grams = None
            item.estimated_consumed_ratio = 1.0
        elif item.leftover_weight_grams is None:
            item.estimated_consumed_ratio = None
        else:
            weight = Decimal(str(item.weight_grams))
            leftover = Decimal(str(item.leftover_weight_grams))
            if leftover > weight * Decimal("1.05"):
                return NeedsReview(status="needs_review", reason_code="EVIDENCE_CONFLICT",
                                   message="餐后剩余重量明显超过餐前整份重量，请复核。")
            leftover = min(weight, leftover)
            item.leftover_weight_grams = float(leftover)
            item.estimated_consumed_ratio = float(((weight - leftover) / weight).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP))
    return result


class LangChainMealRunner:
    """Production meal runner orchestrating MCP prefetch, media download, and LangChain loop."""

    def __init__(
        self,
        *,
        settings: MealSettings | None = None,
        debug_override: str | None = None,
        mcp_connector: Callable[..., Any] | None = None,
        image_loader: Callable[..., Any] | None = None,
        model_builder: Callable[[MealSettings], Any] | None = None,
        agent_builder: Callable[..., Any] | None = None,
    ) -> None:
        self._settings = settings
        self._debug_override = debug_override
        self._mcp_connector = mcp_connector
        self._image_loader = image_loader
        self._model_builder = model_builder
        self._agent_builder = agent_builder

    async def run(
        self, *, task_id: str, attempt_id: str, trace_id: str = ""
    ) -> dict[str, object]:
        started = time.perf_counter()
        stage = "init"
        status = "error"
        reason_code: str | None = None
        error_type: str | None = None
        mcp = None

        with log_context(
            trace_id=trace_id or None,
            task_id=str(task_id),
            attempt_id=str(attempt_id),
        ):
            try:
                task_id = str(UUID(task_id))
                attempt_id = str(UUID(attempt_id))

                stage = "settings"
                settings = (
                    self._settings
                    if self._settings is not None
                    else (
                        load_meal_settings(debug_override=self._debug_override)
                        if self._debug_override is not None
                        else load_meal_settings()
                    )
                )
                tracer = DebugTracer(settings.debug_level, trace_id=trace_id or "-")
                log_event(
                    "meal.started",
                    level="INFO",
                    model=settings.model,
                    debug_level=settings.debug_level,
                )

                stage = "mcp"
                connector = self._mcp_connector or connect_healthmind_mcp
                mcp = await connector(settings, task_id=task_id, attempt_id=attempt_id)

                stage = "images"
                images_or_review, image_error_type = await self._prepare_images(
                    settings, mcp
                )
                if isinstance(images_or_review, NeedsReview):
                    if (mcp.capture_payload or {}).get("analysis_mode") == "portion_refinement":
                        raise ValueError("Refinement images unavailable")
                    status, reason_code = "needs_review", images_or_review.reason_code
                    error_type = image_error_type
                    return result_dict(images_or_review)
                images = images_or_review

                stage = "context"
                capture_context = self._resolve_capture_context(mcp)
                log_event(
                    "meal.context",
                    level="INFO",
                    images=len(images),
                    notes_present=bool(capture_context.notes),
                )

                stage = "prompt"
                if capture_context.analysis_mode == "portion_refinement":
                    system_prompt = REFINEMENT_PROMPT
                else:
                    system_prompt = build_system_prompt()
                    if capture_context.image_urls[0].image_id is not None:
                        system_prompt += STAGES_PROMPT

                stage = "model"
                model = (self._model_builder or build_meal_model)(settings)

                stage = "agent_build"
                agent = (self._agent_builder or build_meal_agent)(
                    model, mcp.tools, system_prompt
                )

                stage = "agent_invoke"
                response = await self._invoke_agent(
                    agent,
                    mcp=mcp,
                    notes=capture_context.notes,
                    images=images,
                    tracer=tracer,
                )

                stage = "contract"
                parsed, contract_error_type = self._verify_and_parse(
                    mcp, response, tracer, capture_context
                )
                if contract_error_type is not None:
                    error_type = contract_error_type
                if isinstance(parsed, NeedsReview):
                    status, reason_code = "needs_review", parsed.reason_code
                else:
                    status = "analysis"
                result = parsed.model_dump(mode="json", exclude_none=True)
                if tracer.full:
                    tracer.content(
                        "meal.result",
                        json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                    )
                stage = "done"
                return result
            except Exception as exception:
                error_type = type(exception).__name__
                mcp_stage = getattr(exception, "stage", None)
                log_exception(
                    "meal.failed",
                    exception,
                    stage=mcp_stage or stage,
                    mcp_stage=mcp_stage,
                    status=status,
                    reason_code=reason_code,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )
                raise
            finally:
                await self._close_mcp(mcp)
                log_event(
                    "meal.finished",
                    level="INFO",
                    stage=stage,
                    status=status,
                    reason_code=reason_code,
                    error_type=error_type,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )

    async def _prepare_images(
        self, settings: MealSettings, mcp: Any
    ) -> tuple[list[CapturedImage] | NeedsReview, str | None]:
        raw_images = (
            mcp.capture_payload.get("image_urls", []) if mcp.capture_payload else []
        )
        candidate_count = len(raw_images) if isinstance(raw_images, list) else 0
        images_started = time.perf_counter()
        loader = self._image_loader or load_captured_images
        try:
            images = await loader(
                raw_images,
                allowed_hosts=settings.media_allowed_hosts,
                max_images=settings.max_images,
                max_image_bytes=settings.max_image_bytes,
                max_total_bytes=settings.max_total_image_bytes,
            )
        except ImageInputError as exception:
            error_type = type(exception).__name__
            log_event(
                "meal.images.unavailable",
                level="WARNING",
                reason_code="IMAGE_UNAVAILABLE",
                error_type=error_type,
                error_message=str(exception),
                candidate_count=candidate_count,
                duration_ms=int((time.perf_counter() - images_started) * 1000),
            )
            return (
                NeedsReview(
                    status="needs_review",
                    reason_code="IMAGE_UNAVAILABLE",
                    message="授权餐食图片当前不可用或不符合安全要求，请确认图片后重试。",
                ),
                error_type,
            )

        if not images:
            log_event(
                "meal.images.unavailable",
                level="WARNING",
                reason_code="IMAGE_UNAVAILABLE",
                reason="no_images",
                candidate_count=candidate_count,
                duration_ms=int((time.perf_counter() - images_started) * 1000),
            )
            return (
                NeedsReview(
                    status="needs_review",
                    reason_code="IMAGE_UNAVAILABLE",
                    message="本次餐食没有可用的授权图片，无法可靠识别。",
                ),
                None,
            )

        log_event(
            "meal.images.loaded",
            level="INFO",
            count=len(images),
            total_bytes=sum(len(image.data) for image in images),
            mime_types=[image.mime_type for image in images],
            duration_ms=int((time.perf_counter() - images_started) * 1000),
        )
        return images, None

    @staticmethod
    def _resolve_capture_context(mcp: Any) -> CaptureContext:
        cached = getattr(mcp, "capture_context", None)
        if isinstance(cached, CaptureContext):
            return cached
        return parse_capture_context(mcp.capture_payload or {})

    async def _invoke_agent(
        self,
        agent: Any,
        *,
        mcp: Any,
        notes: str | None,
        images: list[CapturedImage],
        tracer: DebugTracer,
    ) -> dict[str, Any]:
        message, part_count = build_meal_user_message(notes, images)
        config: dict[str, Any] = {"recursion_limit": _RECURSION_LIMIT}
        if tracer.enabled:
            config["callbacks"] = [DebugTraceCallback(tracer)]

        log_event(
            "meal.agent.started",
            level="INFO",
            tools=len(mcp.tools),
            message_parts=part_count,
            recursion_limit=_RECURSION_LIMIT,
        )
        invoke_started = time.perf_counter()
        response = await agent.ainvoke({"messages": [message]}, config=config)
        messages = response.get("messages")
        try:
            output_chars = len(extract_final_text(response))
        except Exception:
            output_chars = 0
        log_event(
            "meal.agent.finished",
            level="INFO",
            duration_ms=int((time.perf_counter() - invoke_started) * 1000),
            messages=len(messages) if isinstance(messages, list) else 0,
            output_chars=output_chars,
        )
        return response

    @staticmethod
    def _verify_and_parse(
        mcp: Any, response: dict[str, Any], tracer: DebugTracer, context: CaptureContext
    ) -> tuple[MealAnalysis | NeedsReview | RefinementResult, str | None]:
        missing_tools = sorted(REQUIRED_CONTEXT_TOOLS - mcp.presented)
        if missing_tools:
            log_event("meal.tools.missing", level="ERROR", missing=missing_tools)
            raise McpSetupError(
                f"Agent 未读取所需的 HealthMind 上下文工具：{', '.join(missing_tools)}",
                stage="tools",
            )
        final_text = extract_final_text(response)
        if tracer.full:
            tracer.content("meal.model_output", final_text)
        if context.analysis_mode == "portion_refinement":
            return refine(final_text, context), None
        try:
            result = parse_meal_result(final_text)
            if isinstance(result, MealAnalysis):
                if context.image_urls[0].image_id is not None or result.image_stages is not None:
                    check_images(result.image_stages or [], context)
                    stages = {i.stage for i in result.image_stages}
                    if "before_meal" not in stages:
                        return NeedsReview(status="needs_review", reason_code="MISSING_BEFORE_MEAL_IMAGE",
                                           message="缺少可确认的餐前照片。"), None
                    if result.portion_basis == "before_after" and "after_meal" not in stages:
                        raise ValueError("Missing after-meal evidence")
            return normalize_portions(result), None
        except (ValidationError, ValueError, json.JSONDecodeError) as exception:
            error_type = type(exception).__name__
            validation_errors = (
                render_exception(exception, content=False)[1]
                if isinstance(exception, ValidationError)
                else None
            )
            log_event(
                "meal.contract.invalid",
                level="WARNING",
                error_type=error_type,
                error_message=str(exception),
                output_chars=len(final_text),
                validation_errors=validation_errors,
            )
            return (
                NeedsReview(
                    status="needs_review",
                    reason_code="CONTRACT_INVALID",
                    message="模型结果不是符合 HealthMind 契约的严格 JSON，未生成可入库结果。",
                ),
                error_type,
            )

    @staticmethod
    async def _close_mcp(mcp: Any) -> None:
        if mcp is None:
            return
        try:
            await mcp.aclose()
        except Exception as exception:
            log_exception(
                "meal.mcp.close_failed",
                exception,
                level="WARNING",
                stage="close",
            )


_DEFAULT_RUNNER = LangChainMealRunner()


async def run_meal_analysis(
    *,
    task_id: str,
    attempt_id: str,
    trace_id: str = "",
    settings: MealSettings | None = None,
    debug_override: str | None = None,
    runner: MealRunner | None = None,
) -> dict[str, object]:
    """Run one attempt through a swappable runner and return the shared result contract."""
    selected = (
        runner
        if runner is not None
        else (
            LangChainMealRunner(settings=settings, debug_override=debug_override)
            if settings is not None or debug_override is not None
            else _DEFAULT_RUNNER
        )
    )
    return await selected.run(
        task_id=task_id,
        attempt_id=attempt_id,
        trace_id=trace_id,
    )
