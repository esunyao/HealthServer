"""Read-only HealthMind MCP integration boundary."""

from .client import HealthMindMcpSession, connect_healthmind_mcp
from .context import (
    MAX_CONTEXT_CHARS,
    CaptureContext,
    ConfirmedCaptureImage,
    DecodedContext,
    McpSetupError,
    decode_context_payload,
    is_sensitive_context_key,
    parse_capture_context,
    parse_mcp_result,
    sanitize_context_payload,
)
from .tools import (
    CAPTURE_CONTEXT_TOOL,
    NUTRITION_CONTEXT_TOOL,
    REQUIRED_CONTEXT_TOOLS,
    AttemptContextToolset,
    McpSdkRemoteTool,
    bind_context_tools,
    find_required_tool,
    invoke_remote_tool,
    normalize_tool_name,
    stable_tool_call_id,
)

__all__ = [
    "CAPTURE_CONTEXT_TOOL",
    "NUTRITION_CONTEXT_TOOL",
    "REQUIRED_CONTEXT_TOOLS",
    "MAX_CONTEXT_CHARS",
    "CaptureContext",
    "ConfirmedCaptureImage",
    "DecodedContext",
    "McpSetupError",
    "AttemptContextToolset",
    "McpSdkRemoteTool",
    "HealthMindMcpSession",
    "connect_healthmind_mcp",
    "parse_capture_context",
    "parse_mcp_result",
    "sanitize_context_payload",
    "is_sensitive_context_key",
    "decode_context_payload",
    "bind_context_tools",
    "find_required_tool",
    "invoke_remote_tool",
    "normalize_tool_name",
    "stable_tool_call_id",
]
