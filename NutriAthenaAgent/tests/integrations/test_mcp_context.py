from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import ToolMessage
from mcp.types import CallToolResult, TextContent

from nutriathena_agent.integrations.mcp import (
    MAX_CONTEXT_CHARS,
    CaptureContext,
    McpSetupError,
    decode_context_payload,
    parse_capture_context,
    parse_mcp_result,
)
from ._fakes import capture_payload


@pytest.mark.parametrize(
    "wrap",
    [
        lambda payload: payload,
        lambda payload: json.dumps(payload),
        lambda payload: {"structuredContent": payload},
        lambda payload: {"content": [{"type": "text", "text": json.dumps(payload)}]},
        lambda payload: ([{"type": "text", "text": "ignored"}], {"structured_content": payload}),
        lambda payload: SimpleNamespace(structuredContent=payload),
        lambda payload: ToolMessage(
            content="ignored", artifact={"structured_content": payload}, tool_call_id="offline"
        ),
        lambda payload: ToolMessage(content=json.dumps(payload), tool_call_id="offline"),
        lambda payload: CallToolResult(
            content=[TextContent(type="text", text=json.dumps(payload))], isError=False
        ),
        lambda payload: CallToolResult(
            content=[TextContent(type="text", text="not JSON")],
            structuredContent=payload,
            isError=False,
        ),
    ],
    ids=[
        "plain-object",
        "json-text",
        "structured-dict",
        "content-dict",
        "artifact",
        "sdk-like",
        "tool-artifact",
        "tool-text",
        "sdk-text",
        "sdk-structured",
    ],
)
def test_mcp_context_supports_existing_json_and_artifact_shapes(wrap):
    payload = capture_payload(notes="用户备注")
    decoded = decode_context_payload(wrap(payload), capture=True)
    assert decoded.raw_payload == payload
    assert decoded.capture_context is not None
    assert decoded.capture_context.notes == "用户备注"
    parsed_safe = json.loads(decoded.safe_json)
    assert parsed_safe["notes"] == "用户备注"
    assert parsed_safe["confirmed_image_count"] == 1
    assert "image_urls" not in parsed_safe


def test_mcp_parser_joins_multiple_text_blocks_and_ignores_non_text():
    content = [
        {"type": "image", "data": "unused"},
        TextContent(type="text", text='{"age_years":'),
        {"type": "text", "text": "18}"},
    ]
    assert parse_mcp_result(content) == {"age_years": 18}


@pytest.mark.parametrize(
    "response",
    [
        {"isError": True, "structuredContent": {"age_years": 18}},
        SimpleNamespace(isError=True, structuredContent={"age_years": 18}),
        CallToolResult(content=[], structuredContent={"age_years": 18}, isError=True),
    ],
)
def test_error_envelopes_cannot_supply_context(response):
    with pytest.raises(McpSetupError, match="tool returned an error") as caught:
        decode_context_payload(response, capture=False)
    assert caught.value.stage == "parse_context"


@pytest.mark.parametrize("response", [[], [{"type": "image"}], object()])
def test_mcp_parser_rejects_responses_without_json(response):
    with pytest.raises(McpSetupError) as caught:
        parse_mcp_result(response)
    assert caught.value.stage == "parse_context"


def test_mcp_parser_preserves_json_error_as_cause():
    with pytest.raises(McpSetupError, match="invalid JSON") as caught:
        parse_mcp_result("invalid JSON")
    assert isinstance(caught.value.__cause__, json.JSONDecodeError)
    assert caught.value.stage == "parse_context"


@pytest.mark.parametrize("payload", ["[]", "null", "1", '"text"'])
def test_context_requires_an_object(payload):
    with pytest.raises(McpSetupError, match="JSON object") as caught:
        decode_context_payload(payload, capture=False)
    assert caught.value.stage == "nutrition_context"


def test_nutrition_context_recursively_removes_sensitive_fields_and_urls():
    payload = {
        "age_years": 18,
        "nested": [
            {
                "subjectId": "private-id",
                "Authorization": "private-auth",
                "refresh-token": "private-token",
                "api_key": "private-key",
                "imageURLs": ["https://media.example.test/signed"],
                "sourceURI": "https://source.example.test",
                "text": "参考 HTTPS://source.example.test/path?secret=hidden",
                "allergies": ["peanut"],
            }
        ],
    }
    decoded = decode_context_payload(payload, capture=False)
    assert decoded.raw_payload is payload
    assert decoded.capture_context is None
    assert json.loads(decoded.safe_json) == {
        "age_years": 18,
        "nested": [{"text": "参考 [URL removed]", "allergies": ["peanut"]}],
    }
    assert "private-" not in decoded.safe_json
    assert "hidden" not in decoded.safe_json


def test_context_size_limit_applies_after_sensitive_fields_are_removed():
    decoded = decode_context_payload(
        {"access_token": "x" * (MAX_CONTEXT_CHARS + 1)}, capture=False
    )
    assert decoded.safe_json == "{}"
    with pytest.raises(McpSetupError, match="safe response size") as caught:
        decode_context_payload({"allergies": ["x" * MAX_CONTEXT_CHARS]}, capture=False)
    assert caught.value.stage == "nutrition_context"


def test_capture_context_notes_schema_and_strict_fields():
    schema = CaptureContext.model_json_schema()
    notes_schema = schema["properties"]["notes"]
    alternatives = notes_schema["anyOf"]
    allowed_types = {item["type"] for item in alternatives}
    string_schema = next(item for item in alternatives if item["type"] == "string")

    assert allowed_types == {"string", "null"}
    assert string_schema["maxLength"] == 1000
    assert parse_capture_context(capture_payload()).notes is None
    assert parse_capture_context(capture_payload(notes="")).notes == ""
    assert parse_capture_context(capture_payload(include_notes=False)).notes is None
    assert parse_capture_context(capture_payload(notes="米饭 150g")).notes == "米饭 150g"

    with pytest.raises(McpSetupError, match="local contract"):
        parse_capture_context(capture_payload(notes="x" * 1001))


@pytest.mark.parametrize(
    "change",
    [
        {"image_urls": []},
        {"consumed_at": "not-a-date"},
        {"capture_session_id": "not-a-uuid"},
        {"image_urls": [{"url": "https://media.example.test/image"}]},
        {"unexpected": True},
    ],
)
def test_capture_contract_validation_preserves_root_cause(change):
    from pydantic import ValidationError

    with pytest.raises(McpSetupError, match="local contract") as caught:
        parse_capture_context({**capture_payload(), **change})
    assert caught.value.stage == "capture_context"
    assert isinstance(caught.value.__cause__, ValidationError)
