from __future__ import annotations

import asyncio
import io
import json
from uuid import UUID, uuid5

import pytest
from langchain_core.messages import ToolMessage

from nutriathena_agent.integrations.mcp import (
    CAPTURE_CONTEXT_TOOL,
    NUTRITION_CONTEXT_TOOL,
    McpSdkRemoteTool,
    McpSetupError,
    bind_context_tools,
    stable_tool_call_id,
)
from nutriathena_agent.observability import DebugLevel, configure_logging
from ._fakes import ATTEMPT_ID, TASK_ID, FakeMcpTool, capture_context_payload


def test_stable_tool_ids_use_full_tool_codes_and_attempt_namespace():
    capture_id = stable_tool_call_id(ATTEMPT_ID, CAPTURE_CONTEXT_TOOL)
    nutrition_id = stable_tool_call_id(ATTEMPT_ID, NUTRITION_CONTEXT_TOOL)
    assert capture_id == str(uuid5(UUID(ATTEMPT_ID), CAPTURE_CONTEXT_TOOL))
    assert nutrition_id == str(uuid5(UUID(ATTEMPT_ID), NUTRITION_CONTEXT_TOOL))
    assert capture_id != nutrition_id
    assert capture_id == stable_tool_call_id(ATTEMPT_ID, CAPTURE_CONTEXT_TOOL)
    with pytest.raises(ValueError, match="attempt_id must be a UUID"):
        stable_tool_call_id("bad-id", CAPTURE_CONTEXT_TOOL)


def test_bindings_accept_iterables_and_normalized_prefixed_names():
    remotes = [
        FakeMcpTool("healthmind__orion_nutrition_context_get", "{}"),
        FakeMcpTool("healthmind__nutrimemo_capture_context_get", capture_context_payload()),
        FakeMcpTool("unapproved.write", "{}"),
    ]
    toolset = bind_context_tools(iter(remotes), task_id=TASK_ID, attempt_id=ATTEMPT_ID)
    assert [tool.name for tool in toolset.tools] == ["capture_context", "nutrition_context"]
    asyncio.run(toolset.tools[1].ainvoke({}))
    assert toolset.called == toolset.presented == {"nutrition_context"}
    assert toolset.missing_required_tools() == ["capture_context"]
    assert remotes[0].calls == [{"taskId": TASK_ID, "attemptId": ATTEMPT_ID}]
    assert remotes[1].calls == remotes[2].calls == []


def test_ambiguous_or_missing_allowlisted_tool_is_rejected_before_any_read():
    ambiguous = [
        FakeMcpTool(CAPTURE_CONTEXT_TOOL, "{}"),
        FakeMcpTool("prefix.nutrimemo.capture_context.get", "{}"),
        FakeMcpTool(NUTRITION_CONTEXT_TOOL, "{}"),
    ]
    with pytest.raises(McpSetupError, match="实际匹配 2 个") as caught:
        bind_context_tools(ambiguous, task_id=TASK_ID, attempt_id=ATTEMPT_ID)
    assert caught.value.stage == "list_tools"
    assert all(remote.calls == [] for remote in ambiguous)

    only_capture = [FakeMcpTool(CAPTURE_CONTEXT_TOOL, "{}")]
    with pytest.raises(McpSetupError, match=NUTRITION_CONTEXT_TOOL):
        bind_context_tools(only_capture, task_id=TASK_ID, attempt_id=ATTEMPT_ID)


def test_prefetched_capture_uses_cache_and_nutrition_remains_model_driven():
    capture = FakeMcpTool(CAPTURE_CONTEXT_TOOL, "not used")
    nutrition = FakeMcpTool(NUTRITION_CONTEXT_TOOL, '{"age_years":18}')
    cached = '{"notes":"米饭约半碗","confirmed_image_count":1}'
    toolset = bind_context_tools(
        [capture, nutrition],
        task_id=TASK_ID,
        attempt_id=ATTEMPT_ID,
        cached_context={"capture_context": cached},
    )
    assert capture.calls == nutrition.calls == []
    assert asyncio.run(toolset.tools[0].ainvoke({})) == cached
    assert toolset.presented == {"capture_context"}
    assert toolset.called == set()
    assert json.loads(asyncio.run(toolset.tools[1].ainvoke({}))) == {"age_years": 18}
    assert toolset.called == {"nutrition_context"}
    assert toolset.missing_required_tools() == []
    assert len(nutrition.calls) == 1
    with pytest.raises(RuntimeError, match="only once"):
        asyncio.run(toolset.tools[0].ainvoke({}))
    with pytest.raises(RuntimeError, match="only once"):
        asyncio.run(toolset.tools[1].ainvoke({}))
    assert len(nutrition.calls) == 1


def test_mcp_wrappers_inject_ids_and_strip_sensitive_fields():
    capture = FakeMcpTool(
        CAPTURE_CONTEXT_TOOL,
        json.dumps(
            capture_context_payload(url="https://storage.invalid/photo?X-Amz-Signature=secret")
        ),
    )
    nutrition = FakeMcpTool(
        NUTRITION_CONTEXT_TOOL,
        '{"subject_id":"user-id","allergies":[],"age_years":18}',
    )
    toolset = bind_context_tools([capture, nutrition], task_id=TASK_ID, attempt_id=ATTEMPT_ID)

    capture_result = asyncio.run(toolset.tools[0].ainvoke({}))
    nutrition_result = asyncio.run(toolset.tools[1].ainvoke({}))

    assert capture.calls == [{"taskId": TASK_ID, "attemptId": ATTEMPT_ID}]
    assert nutrition.calls == [{"taskId": TASK_ID, "attemptId": ATTEMPT_ID}]
    assert capture.metadata == [{"tool_call_id": stable_tool_call_id(ATTEMPT_ID, CAPTURE_CONTEXT_TOOL)}]
    assert nutrition.metadata == [{"tool_call_id": stable_tool_call_id(ATTEMPT_ID, NUTRITION_CONTEXT_TOOL)}]
    assert "X-Amz-Signature" not in capture_result
    assert "storage.invalid" not in capture_result
    assert "capture_session_id" not in capture_result
    assert json.loads(capture_result)["notes"] == "米饭约半碗"
    assert json.loads(capture_result)["confirmed_image_count"] == 1
    assert "subject_id" not in nutrition_result
    assert toolset.capture_context is not None
    assert toolset.capture_context.notes == "米饭约半碗"


def test_sdk_mcp_adapter_uses_reserved_request_meta_and_structured_tool_message():
    class Session:
        def __init__(self):
            self.calls = []

        async def call_tool(self, name, *, arguments, meta):
            self.calls.append((name, arguments, meta))
            return {"structuredContent": capture_context_payload()}

    async def invoke():
        session = Session()
        remote = [
            McpSdkRemoteTool(session, CAPTURE_CONTEXT_TOOL),
            McpSdkRemoteTool(session, NUTRITION_CONTEXT_TOOL),
        ]
        toolset = bind_context_tools(remote, task_id=TASK_ID, attempt_id=ATTEMPT_ID)
        await toolset.tools[0].ainvoke({})
        await toolset.tools[1].ainvoke({})
        assert session.calls == [
            (
                CAPTURE_CONTEXT_TOOL,
                {"taskId": TASK_ID, "attemptId": ATTEMPT_ID},
                {"tool_call_id": stable_tool_call_id(ATTEMPT_ID, CAPTURE_CONTEXT_TOOL)},
            ),
            (
                NUTRITION_CONTEXT_TOOL,
                {"taskId": TASK_ID, "attemptId": ATTEMPT_ID},
                {"tool_call_id": stable_tool_call_id(ATTEMPT_ID, NUTRITION_CONTEXT_TOOL)},
            ),
        ]

    asyncio.run(invoke())

    message = ToolMessage(
        content="",
        artifact={"structured_content": capture_context_payload()},
        tool_call_id="mcp-test-call",
        name="capture_context",
    )
    toolset = bind_context_tools(
        [FakeMcpTool(CAPTURE_CONTEXT_TOOL, message), FakeMcpTool(NUTRITION_CONTEXT_TOOL, "{}")],
        task_id=TASK_ID,
        attempt_id=ATTEMPT_ID,
    )
    parsed = json.loads(asyncio.run(toolset.tools[0].ainvoke({})))
    assert parsed["meal_type"] == "lunch"
    assert parsed["confirmed_image_count"] == 1


def test_failed_remote_is_not_retried_or_counted_and_preserves_cause():
    root_cause = OSError("offline transport failure")

    class FailingRemote(FakeMcpTool):
        async def ainvoke(self, arguments):
            self.calls.append(arguments)
            raise root_cause

    failing = FailingRemote(NUTRITION_CONTEXT_TOOL, None)
    toolset = bind_context_tools(
        [FakeMcpTool(CAPTURE_CONTEXT_TOOL, "{}"), failing],
        task_id=TASK_ID,
        attempt_id=ATTEMPT_ID,
    )
    with pytest.raises(McpSetupError) as caught:
        asyncio.run(toolset.tools[1].ainvoke({}))
    assert caught.value.stage == "tool:nutrition_context"
    assert caught.value.__cause__ is root_cause
    assert toolset.called == toolset.presented == set()
    with pytest.raises(RuntimeError, match="only once"):
        asyncio.run(toolset.tools[1].ainvoke({}))
    assert len(failing.calls) == 1


def test_is_error_response_is_not_presented_or_retried():
    failing = FakeMcpTool(
        NUTRITION_CONTEXT_TOOL,
        {"isError": True, "structuredContent": {"age_years": 18}},
    )
    toolset = bind_context_tools(
        [FakeMcpTool(CAPTURE_CONTEXT_TOOL, "{}"), failing],
        task_id=TASK_ID,
        attempt_id=ATTEMPT_ID,
    )
    with pytest.raises(McpSetupError, match="tool returned an error"):
        asyncio.run(toolset.tools[1].ainvoke({}))
    with pytest.raises(RuntimeError, match="only once"):
        asyncio.run(toolset.tools[1].ainvoke({}))
    assert len(failing.calls) == 1
    assert toolset.called == toolset.presented == set()


def test_concurrent_model_invocations_make_at_most_one_remote_read():
    class SlowRemote(FakeMcpTool):
        async def ainvoke(self, arguments):
            self.calls.append(arguments)
            await asyncio.sleep(0)
            return "{}"

    nutrition = SlowRemote(NUTRITION_CONTEXT_TOOL, None)
    toolset = bind_context_tools(
        [FakeMcpTool(CAPTURE_CONTEXT_TOOL, "{}"), nutrition],
        task_id=TASK_ID,
        attempt_id=ATTEMPT_ID,
    )

    async def invoke():
        return await asyncio.gather(
            toolset.tools[1].ainvoke({}),
            toolset.tools[1].ainvoke({}),
            return_exceptions=True,
        )

    outcomes = asyncio.run(invoke())
    assert outcomes[0] == "{}"
    assert isinstance(outcomes[1], RuntimeError)
    assert len(nutrition.calls) == 1
    assert toolset.called == toolset.presented == {"nutrition_context"}


def test_failed_tool_log_preserves_stage_and_cause_chain_and_removes_signed_urls():
    stream = io.StringIO()
    configure_logging(
        DebugLevel.TRACE, sink=stream, level="DEBUG", file_path=None, color="never", force=True
    )

    class FailingRemote(FakeMcpTool):
        async def ainvoke(self, arguments):
            try:
                raise OSError("offline remote https://media.example.test/image?token=never-log")
            except OSError as exception:
                raise RuntimeError("SDK read failed") from exception

    toolset = bind_context_tools(
        [FakeMcpTool(CAPTURE_CONTEXT_TOOL, "{}"), FailingRemote(NUTRITION_CONTEXT_TOOL, None)],
        task_id=TASK_ID,
        attempt_id=ATTEMPT_ID,
    )
    with pytest.raises(McpSetupError):
        asyncio.run(toolset.tools[1].ainvoke({}))
    output = stream.getvalue()
    assert "[ERROR] mcp | mcp.tool.finished" in output
    assert "mcp_stage=tool:nutrition_context" in output
    assert "RuntimeError" in output
    assert "OSError" in output
    assert "direct cause" in output
    assert "media.example.test/image" not in output
    assert "never-log" not in output
