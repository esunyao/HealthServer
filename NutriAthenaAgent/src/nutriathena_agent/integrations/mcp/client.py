"""Authenticated streamable HTTP MCP session manager for HealthMind context reads."""

from __future__ import annotations

import time
from contextlib import AsyncExitStack
from typing import Any
from urllib.parse import urlsplit

from langchain_core.tools import BaseTool

from ...config import MealSettings
from ...observability import log_event, log_exception
from ..auth import OAuthTokenError, fetch_client_credentials_token
from .context import CaptureContext, McpSetupError, decode_context_payload
from .tools import (
    CAPTURE_CONTEXT_TOOL,
    NUTRITION_CONTEXT_TOOL,
    AttemptContextToolset,
    McpSdkRemoteTool,
    bind_context_tools,
    find_required_tool,
    invoke_remote_tool,
    stable_tool_call_id,
)


def _extract_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except (TypeError, ValueError):
        return ""


async def _fetch_mcp_token(settings: MealSettings) -> str:
    started = time.perf_counter()
    scopes = settings.mcp_scopes or ""
    log_event(
        "mcp.oauth.started",
        level="DEBUG",
        token_host=_extract_host(settings.token_url),
        scope_count=len(scopes.split()),
    )
    try:
        token, status_code = await fetch_client_credentials_token(
            token_url=settings.token_url,
            client_id=settings.oauth_client_id,
            client_secret=settings.oauth_client_secret,
            scope=scopes,
            timeout=15.0,
        )
    except OAuthTokenError as error:
        log_event(
            "mcp.oauth.finished",
            level="DEBUG",
            status="error",
            status_code=error.status_code,
            duration_ms=int((time.perf_counter() - started) * 1000),
            error_type=type(error.__cause__).__name__
            if error.__cause__ is not None
            else "McpSetupError",
        )
        setup_error = McpSetupError(str(error), stage="oauth")
        for note in getattr(error, "__notes__", ()):
            setup_error.add_note(note)
        raise setup_error from error.__cause__

    log_event(
        "mcp.oauth.finished",
        level="DEBUG",
        status="success",
        status_code=status_code,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    return token


class HealthMindMcpSession:
    """Own one authenticated MCP transport session and its per-attempt bound tools."""

    def __init__(self, stack: AsyncExitStack | Any, toolset: AttemptContextToolset) -> None:
        self._stack = stack
        self._toolset = toolset

    @property
    def tools(self) -> list[BaseTool]:
        return self._toolset.tools

    @property
    def called(self) -> set[str]:
        return self._toolset.called

    @property
    def presented(self) -> set[str]:
        return self._toolset.presented

    @property
    def capture_payload(self) -> dict[str, Any]:
        return self._toolset.capture_payload

    @property
    def capture_context(self) -> CaptureContext | None:
        return self._toolset.capture_context

    def missing_required_tools(self) -> list[str]:
        return self._toolset.missing_required_tools()

    async def aclose(self) -> None:
        if self._stack is not None:
            await self._stack.aclose()

    async def __aenter__(self) -> HealthMindMcpSession:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    @classmethod
    async def connect(
        cls,
        settings: MealSettings,
        *,
        task_id: str,
        attempt_id: str,
    ) -> HealthMindMcpSession:
        """Open one authenticated MCP session, validate both reads, and prefetch capture."""
        token = await _fetch_mcp_token(settings)
        stage = "connect"
        connected_at = time.perf_counter()
        log_event(
            "mcp.connect.started",
            level="DEBUG",
            mcp_host=_extract_host(settings.mcp_url),
        )
        stack = AsyncExitStack()
        try:
            from mcp import ClientSession
            from mcp.client.streamable_http import streamablehttp_client

            read_stream, write_stream, _ = await stack.enter_async_context(
                streamablehttp_client(
                    settings.mcp_url,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=20,
                    sse_read_timeout=20,
                )
            )
            stage = "initialize"
            session = await stack.enter_async_context(
                ClientSession(read_stream, write_stream)
            )
            await session.initialize()

            stage = "list_tools"
            listed = await session.list_tools()
            tool_names = [item.name for item in listed.tools]
            log_event(
                "mcp.connected",
                level="INFO",
                mcp_host=_extract_host(settings.mcp_url),
                tool_count=len(tool_names),
                tools=tool_names[:20],
                duration_ms=int((time.perf_counter() - connected_at) * 1000),
            )
            remote_tools = [
                McpSdkRemoteTool(session, item.name) for item in listed.tools
            ]
            capture = find_required_tool(remote_tools, CAPTURE_CONTEXT_TOOL)
            find_required_tool(remote_tools, NUTRITION_CONTEXT_TOOL)

            stage = "capture_prefetch"
            prefetch_started = time.perf_counter()
            response = await invoke_remote_tool(
                capture,
                {"taskId": task_id, "attemptId": attempt_id},
                stable_tool_call_id(attempt_id, CAPTURE_CONTEXT_TOOL),
            )
            decoded = decode_context_payload(response, capture=True)
            images = decoded.raw_payload.get("image_urls")
            log_event(
                "mcp.capture.prefetched",
                level="INFO",
                image_count=len(images) if isinstance(images, list) else 0,
                notes_present=bool(decoded.raw_payload.get("notes")),
                duration_ms=int((time.perf_counter() - prefetch_started) * 1000),
            )

            stage = "bind_tools"
            toolset = bind_context_tools(
                remote_tools,
                task_id=task_id,
                attempt_id=attempt_id,
                cached_context={"capture_context": decoded.safe_json},
                capture_payload=dict(decoded.raw_payload),
                capture_context=decoded.capture_context,
                prefetched_tools=("capture_context",),
            )
            return cls(stack, toolset)
        except BaseException as exception:
            try:
                await stack.aclose()
            except BaseException as close_exception:
                log_exception(
                    "mcp.close.failed",
                    close_exception,
                    level="WARNING",
                    mcp_stage=stage,
                )
                add_note = getattr(exception, "add_note", None)
                if callable(add_note):
                    add_note(f"MCP cleanup failed: {type(close_exception).__name__}")
            if not isinstance(exception, Exception) or isinstance(
                exception, McpSetupError
            ):
                raise
            raise McpSetupError(
                "Unable to load the required read-only HealthMind MCP tools",
                stage=stage,
            ) from exception


connect_healthmind_mcp = HealthMindMcpSession.connect
