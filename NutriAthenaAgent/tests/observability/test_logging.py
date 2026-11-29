from __future__ import annotations

import io
import json
import logging
import re

import pytest
from loguru import logger
from pydantic import BaseModel, ValidationError

from nutriathena_agent.observability import (
    DebugLevel, LogFormat, configure_logging, log_context, log_event, log_exception,
)

_ANSI_RE = re.compile(r"\[[0-9;?]*[ -/]*[@-~]")


class _TtyStringIO(io.StringIO):
    def isatty(self) -> bool:
        return True



def _capture(
    level: DebugLevel = DebugLevel.TRACE,
    log_format: LogFormat = LogFormat.TEXT,
    *,
    color: str = "never",
) -> io.StringIO:
    stream = io.StringIO()
    configure_logging(
        level,
        sink=stream,
        log_format=log_format,
        level="DEBUG",
        file_path=None,
        color=color,
        force=True,
    )
    return stream



def test_text_event_contains_context_and_fields():
    stream = _capture()
    with log_context(trace_id="trace-1", run_id="run-1"):
        log_event("meal.started", model="test-model", attempt_id="attempt-1")

    output = stream.getvalue().strip()
    assert re.match(r"^\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[INFO\] [^ |]+ \| meal\.started ", output)
    assert "event=" not in output
    assert "model=test-model" in output
    assert "[trace=trace-1 run=run-1 attempt=attempt-1]" in output
    assert output.endswith("[trace=trace-1 run=run-1 attempt=attempt-1]")



def test_json_event_is_flat_and_parseable():
    stream = _capture(log_format=LogFormat.JSON)
    with log_context(trace_id="trace-1"):
        log_event("meal.started", model="test-model", count=2)

    lines = [line for line in stream.getvalue().splitlines() if line.strip()]
    payload = json.loads(lines[0])
    assert payload["level"] == "INFO"
    assert payload["event"] == "meal.started"
    assert payload["trace_id"] == "trace-1"
    assert payload["model"] == "test-model"
    assert payload["count"] == 2
    assert "timestamp" in payload



def test_exception_log_includes_chained_cause_and_redacts_credentials():
    stream = _capture()

    try:
        try:
            raise ConnectionError("connect failed https://issuer.test/token?token=never-log")
        except ConnectionError as inner:
            raise RuntimeError("outer failure") from inner
    except RuntimeError as outer:
        log_exception("test.failed", outer)

    output = stream.getvalue()
    assert "RuntimeError" in output
    assert "ConnectionError" in output
    assert "direct cause" in output
    assert "issuer.test" not in output
    assert "never-log" not in output



def test_validation_error_is_summarized_outside_full_mode():
    class Payload(BaseModel):
        notes: str

    stream = _capture()
    try:
        Payload(notes=123)
    except ValidationError as exception:
        log_exception("test.validation", exception)

    output = stream.getvalue()
    assert "ValidationError" in output
    assert "notes" in output
    assert "string_type" in output
    assert "123" not in output
    assert "input_value" not in output



def test_validation_error_keeps_input_in_full_mode():
    class Payload(BaseModel):
        notes: str

    stream = _capture(DebugLevel.FULL)
    try:
        Payload(notes=123)
    except ValidationError as exception:
        log_exception("test.validation", exception)

    output = stream.getvalue()
    assert "ValidationError" in output
    assert "input_value" in output



def test_intercept_handler_routes_uvicorn_and_suppresses_third_party_debug():
    stream = _capture()
    configure_logging(
        DebugLevel.TRACE,
        sink=stream,
        log_format=LogFormat.TEXT,
        level="DEBUG",
        file_path=None,
        color="never",
        intercept_stdlib=True,
        force=True,
    )

    logging.getLogger("uvicorn.error").info("hello from uvicorn")
    logging.getLogger("httpx").debug("secret third-party debug")

    output = stream.getvalue()
    assert "[INFO] uvicorn | hello from uvicorn" in output
    assert "uvicorn.error" not in output
    assert "secret third-party debug" not in output



def test_file_sink_writes_rendered_events(tmp_path):
    stream = _capture()
    log_path = tmp_path / "nutriathena-agent.log"
    configure_logging(
        DebugLevel.TRACE,
        sink=stream,
        log_format=LogFormat.TEXT,
        level="DEBUG",
        file_path=str(log_path),
        color="never",
        force=True,
    )

    log_event("file.test", value=1)
    logger.complete()

    file_text = log_path.read_text(encoding="utf-8")
    assert "| file.test value=1" in file_text



def test_color_always_renders_level_and_prefix_ansi():
    stream = _capture(color="always")
    log_event("meal.started", level="SUCCESS", model="test-model", status_code=200)

    output = stream.getvalue()
    assert "\x1b[32m" in output
    assert "\x1b[36m\x1b[4m" in output
    assert "\x1b[0m" in output
    plain = _ANSI_RE.sub("", output)
    assert "[SUCCESS]" in plain
    assert "| meal.started model=test-model status_code=200" in plain



def test_color_never_has_no_ansi():
    stream = _capture(color="never")
    log_event("meal.started")

    assert "\x1b[" not in stream.getvalue()



def test_color_auto_does_not_color_stringio(monkeypatch):
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    stream = _capture(color="auto")
    log_event("meal.started")

    assert "\x1b[" not in stream.getvalue()



def test_color_auto_respects_no_color_and_force_color(monkeypatch):
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    stream = _TtyStringIO()
    configure_logging(
        DebugLevel.TRACE,
        sink=stream,
        log_format=LogFormat.TEXT,
        level="DEBUG",
        file_path=None,
        color="auto",
        force=True,
    )
    log_event("color.tty")
    assert "\x1b[" in stream.getvalue()

    monkeypatch.setenv("NO_COLOR", "1")
    no_color_stream = _TtyStringIO()
    configure_logging(
        DebugLevel.TRACE,
        sink=no_color_stream,
        log_format=LogFormat.TEXT,
        level="DEBUG",
        file_path=None,
        color="auto",
        force=True,
    )
    log_event("color.no_color")
    assert "\x1b[" not in no_color_stream.getvalue()

    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("FORCE_COLOR", "1")
    forced_stream = io.StringIO()
    configure_logging(
        DebugLevel.TRACE,
        sink=forced_stream,
        log_format=LogFormat.TEXT,
        level="DEBUG",
        file_path=None,
        color="auto",
        force=True,
    )
    log_event("color.force")
    assert "\x1b[" in forced_stream.getvalue()



def test_color_rejects_unknown_value(monkeypatch):
    monkeypatch.setenv("NUTRIATHENA_LOG_COLOR", "rainbow")
    with pytest.raises(RuntimeError, match="NUTRIATHENA_LOG_COLOR"):
        configure_logging(
            DebugLevel.TRACE,
            sink=io.StringIO(),
            log_format=LogFormat.TEXT,
            level="DEBUG",
            file_path=None,
            force=True,
        )



def test_file_sink_stays_plain_when_console_is_colored(tmp_path):
    stream = _capture(color="always")
    log_path = tmp_path / "colored-console.log"
    configure_logging(
        DebugLevel.TRACE,
        sink=stream,
        log_format=LogFormat.TEXT,
        level="DEBUG",
        file_path=str(log_path),
        color="always",
        force=True,
    )

    log_event("file.test", value=1)
    logger.complete()

    assert "\x1b[" in stream.getvalue()
    file_text = log_path.read_text(encoding="utf-8")
    assert "\x1b[" not in file_text
    assert "| file.test value=1" in file_text



def test_user_content_ansi_is_stripped():
    stream = _capture(color="never")
    log_event("ansi.test", message="hello \x1b[31mred\x1b[0m <red>tag</red>")

    output = stream.getvalue()
    assert "\x1b[" not in output
    assert "hello red <red>tag</red>" in output



def test_json_is_plain_even_with_color_always():
    stream = _capture(log_format=LogFormat.JSON, color="always")
    log_event("json.test", message="\x1b[31mred\x1b[0m", model="test-model")

    output = stream.getvalue()
    assert "\x1b[" not in output
    payload = json.loads([line for line in output.splitlines() if line.strip()][0])
    assert payload["event"] == "json.test"
    assert payload["message"] == "red"


def test_oversized_json_event_remains_parseable():
    stream = _capture(log_format=LogFormat.JSON)
    log_event("large", **{f"field_{index}": "x" * (64 * 1024) for index in range(8)})

    output = stream.getvalue()
    payload = json.loads(output)
    assert payload["event"] == "large"
    assert payload["truncated"] is True
    assert len(output) <= 256 * 1024


def test_oversized_text_event_is_bounded():
    stream = _capture()
    log_event("large", **{f"field_{index}": "x" * (64 * 1024) for index in range(8)})

    output = stream.getvalue()
    assert "[truncated" in output
    assert len(output) < 256 * 1024 + 100


def test_user_braces_and_loguru_tags_are_never_templates():
    stream = _capture(color="always")
    log_event("literal.{event}<red>", value="{extra[token]} <red>literal</red>", message="{message} <green>hello</green>")

    plain = _ANSI_RE.sub("", stream.getvalue())
    assert "| literal.{event}<red> - {message} <green>hello</green>" in plain
    assert 'value="{extra[token]} <red>literal</red>"' in plain


def test_nonebot_subsystem_name_mapping():
    from nutriathena_agent.observability.formatting import _format_logger_name

    assert _format_logger_name("nutriathena_agent.runtime.manager") == "runtime"
    assert _format_logger_name("nutriathena_agent.api.routes.health") == "api"
    assert _format_logger_name("nutriathena_agent.execution.worker") == "worker"
    assert _format_logger_name("nutriathena_agent.execution.service") == "execution"
    assert _format_logger_name("nutriathena_agent.meal.runner") == "meal"
    assert _format_logger_name("nutriathena_agent.integrations.mcp.client") == "mcp"
    assert _format_logger_name("nutriathena_agent.integrations.media") == "media"
    assert _format_logger_name("nutriathena_agent.integrations.auth") == "auth"
    assert _format_logger_name("nutriathena_agent.integrations.model") == "model"
    assert _format_logger_name("nutriathena_agent.storage.repository") == "storage"
    assert _format_logger_name("nutriathena_agent.cli.commands") == "cli"
    assert _format_logger_name("nutriathena_agent.observability.logging") == "observability"
    assert _format_logger_name("nutriathena_agent.main") == "nutriathena"
    assert _format_logger_name("nutriathena_agent") == "nutriathena"
    assert _format_logger_name("uvicorn.error") == "uvicorn"
    assert _format_logger_name("httpx._client") == "httpx"
    assert _format_logger_name("") == "root"


def test_smart_logfmt_quoting_and_message_placement():
    stream = _capture()
    log_event(
        "meal.failed",
        level="ERROR",
        message="OAuth token endpoint unavailable",
        stage="oauth",
        reason="ttl < 60s",
        empty="",
        items=["a", "b"],
        worker=True,
    )

    line = stream.getvalue().strip()
    assert (
        "| meal.failed - OAuth token endpoint unavailable  "
        'stage=oauth reason="ttl < 60s" empty="" items=["a","b"] worker=true'
        in line
    )


def test_content_block_uses_compact_indented_rail():
    stream = _capture(DebugLevel.FULL)
    with log_context(trace_id="trace-rail"):
        log_event("content", level="DEBUG", label="meal.result", text="line one\n\nline three")

    lines = stream.getvalue().splitlines()[-4:]
    assert "[DEBUG]" in lines[0]
    assert "| content label=meal.result chars=20  [trace=trace-rail]" in lines[0]
    assert lines[1] == "  │ line one"
    assert lines[2] == "  │"
    assert lines[3] == "  │ line three"


def test_json_preserves_full_logger_function_line_and_timestamp():
    stream = _capture(log_format=LogFormat.JSON)
    configure_logging(
        DebugLevel.TRACE,
        sink=stream,
        log_format=LogFormat.JSON,
        level="DEBUG",
        file_path=None,
        color="never",
        intercept_stdlib=True,
        force=True,
    )
    logging.getLogger("uvicorn.error").info("startup ok")

    payload = json.loads([line for line in stream.getvalue().splitlines() if line.strip()][0])
    assert payload["logger"] == "uvicorn.error"
    assert "function" in payload
    assert isinstance(payload["line"], int)
    assert "T" in payload["timestamp"]

