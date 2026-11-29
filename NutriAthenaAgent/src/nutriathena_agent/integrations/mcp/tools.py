"""Per-attempt read-only MCP tool bindings and reserved `_meta` transport."""

from __future__ import annotations

import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid5

from langchain_core.tools import BaseTool, tool

from ...observability import log_event, log_exception
from .context import CaptureContext, McpSetupError, decode_context_payload

CAPTURE_CONTEXT_TOOL = "nutrimemo.capture_context.get"
NUTRITION_CONTEXT_TOOL = "orion.nutrition_context.get"
REQUIRED_CONTEXT_TOOLS = frozenset({"capture_context", "nutrition_context"})

_TOOL_DESCRIPTIONS = {
    "capture_context": (
        "Read authorized capture metadata for this task. "
        "The tool is already bound to its task and attempt."
    ),
    "nutrition_context": (
        "Read authorized minimal nutrition context for this task. "
        "The tool is already bound to its task and attempt."
    ),
}


class McpSdkRemoteTool:
    """Thin adapter around MCP ClientSession that preserves reserved per-call `_meta`."""

    def __init__(self, session: Any, name: str) -> None:
        self.session = session
        self.name = name

    async def invoke_with_meta(
        self, arguments: dict[str, str], tool_call_id: str
    ) -> Any:
        return await self.session.call_tool(
            self.name,
            arguments=arguments,
            meta={"tool_call_id": tool_call_id},
        )


def normalize_tool_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def find_required_tool(
    tools: Iterable[Any], expected: str, *, stage: str = "list_tools"
) -> Any:
    normalized = normalize_tool_name(expected)
    matches = [
        remote
        for remote in tools
        if normalize_tool_name(remote.name) == normalized
        or normalize_tool_name(remote.name).endswith(f"_{normalized}")
    ]
    if len(matches) != 1:
        raise McpSetupError(
            f"HealthMind MCP 必须恰好暴露只读工具 {expected}；实际匹配 {len(matches)} 个",
            stage=stage,
        )
    return matches[0]


def stable_tool_call_id(attempt_id: str, full_tool_code: str) -> str:
    """Derive one stable audit UUIDv5 per attempt and full MCP tool code."""
    try:
        namespace = UUID(attempt_id)
    except ValueError as exception:
        raise ValueError("attempt_id must be a UUID") from exception
    return str(uuid5(namespace, full_tool_code))


async def invoke_remote_tool(
    remote: Any, arguments: dict[str, str], tool_call_id: str
) -> Any:
    invoke_with_meta = getattr(remote, "invoke_with_meta", None)
    if invoke_with_meta is not None:
        return await invoke_with_meta(arguments, tool_call_id)
    # Fallback for offline LangChain tool doubles; production uses McpSdkRemoteTool.
    return await remote.ainvoke(
        {
            "type": "tool_call",
            "id": tool_call_id,
            "name": remote.name,
            "args": arguments,
            "_meta": {"tool_call_id": tool_call_id},
        }
    )


@dataclass
class AttemptContextToolset:
    """Bound read-only context tools and invocation accounting for a single attempt."""

    tools: list[BaseTool]
    called: set[str] = field(default_factory=set)
    presented: set[str] = field(default_factory=set)
    capture_payload: dict[str, Any] = field(default_factory=dict)
    capture_context: CaptureContext | None = None

    def missing_required_tools(self) -> list[str]:
        return sorted(REQUIRED_CONTEXT_TOOLS - self.presented)


def bind_context_tools(
    remote_tools: Iterable[Any],
    *,
    task_id: str,
    attempt_id: str,
    cached_context: dict[str, str] | None = None,
    capture_payload: dict[str, Any] | None = None,
    capture_context: CaptureContext | None = None,
    prefetched_tools: Iterable[str] = (),
) -> AttemptContextToolset:
    """Bind the two allowlisted HealthMind reads to fixed task/attempt audit IDs."""
    remotes_list = list(remote_tools)
    capture_remote = find_required_tool(remotes_list, CAPTURE_CONTEXT_TOOL)
    nutrition_remote = find_required_tool(remotes_list, NUTRITION_CONTEXT_TOOL)
    tool_specs = {
        "capture_context": (capture_remote, CAPTURE_CONTEXT_TOOL, True),
        "nutrition_context": (nutrition_remote, NUTRITION_CONTEXT_TOOL, False),
    }

    toolset = AttemptContextToolset(
        tools=[],
        called=set(prefetched_tools),
        presented=set(),
        capture_payload=capture_payload if capture_payload is not None else {},
        capture_context=capture_context,
    )
    attempted: set[str] = set()

    def make_wrapper(name: str) -> BaseTool:
        remote, full_tool_code, is_capture = tool_specs[name]

        @tool(name, description=_TOOL_DESCRIPTIONS[name])
        async def call_bound_context() -> str:
            if name in attempted:
                raise RuntimeError(f"{name} may be called only once for one meal run")
            attempted.add(name)
            started = time.perf_counter()
            try:
                if cached_context is not None and name in cached_context:
                    result = cached_context[name]
                else:
                    raw = await invoke_remote_tool(
                        remote,
                        {"taskId": task_id, "attemptId": attempt_id},
                        stable_tool_call_id(attempt_id, full_tool_code),
                    )
                    decoded = decode_context_payload(raw, capture=is_capture)
                    result = decoded.safe_json
                    if is_capture:
                        toolset.capture_payload.update(decoded.raw_payload)
                        toolset.capture_context = decoded.capture_context
                    toolset.called.add(name)
            except Exception as exception:
                log_exception(
                    "mcp.tool.finished",
                    exception,
                    level="ERROR",
                    tool=name,
                    status="error",
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    mcp_stage=getattr(exception, "stage", f"tool:{name}"),
                )
                if isinstance(exception, McpSetupError):
                    raise
                raise McpSetupError(
                    f"HealthMind MCP read failed for {name}",
                    stage=f"tool:{name}",
                ) from exception
            log_event(
                "mcp.tool.finished",
                level="INFO",
                tool=name,
                status="success",
                duration_ms=int((time.perf_counter() - started) * 1000),
                result_chars=len(result),
            )
            toolset.presented.add(name)
            return result

        return call_bound_context

    toolset.tools = [
        make_wrapper("capture_context"),
        make_wrapper("nutrition_context"),
    ]
    return toolset
