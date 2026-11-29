from __future__ import annotations

import io
import json
import logging
import re

import pytest
from loguru import logger
from pydantic import BaseModel, ValidationError

from nutriathena_agent.observability import (
    DebugLevel,
    LogFormat,
    configure_logging,
    log_context,
    log_event,
    log_exception,
)

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_TIME_PREFIX_RE = re.compile(r"^\d{2}:\d{2}:\d{2}\.\d{3} ")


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


def test_text_event_uses_compact_layout_event_first_and_trailing_context():
    stream = _capture()
    with log_context(trace_id="trace-1", run_id="run-1"):
        log_event(
            "meal.started",
            model="test-model",
            note="with spaces",
            empty="",
            attempt_id="attempt-1",
        )

    line = stream.getvalue().rstrip("\n")
    assert _TIME_PREFIX_RE.match(line)
    assert " INFO  " in line
    assert " | " not in line
    assert "event=" not in line
    assert "meal.started" in line
    assert "model=test-model" in line
    assert 'note="with spaces"' in line
    assert 'empty=""' in line
    assert "[trace=trace-1 run=run-1 attempt=attempt-1]" in line
    assert line.index("meal.started") < line.index("model=test-model") < line.index("[trace=trace-1")


def test_text_event_strips_package_prefix_and_places_message_before_fields():
    stream = _capture()
    log_event(
        "meal.failed",
        level="WARNING",
        message="OAuth token endpoint could not be reached",
        stage="oauth",
    )

    line = stream.getvalue().rstrip("\n")
    assert " WARN  " in line
    assert "meal.failed" in line
    assert "OAuth token endpoint could not be reached" in line
    assert "stage=oauth" in line
    assert line.index("meal.failed") < line.index("OAuth token endpoint") < line.index("stage=oauth")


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
    assert "T" in payload["timestamp"]


def test_exception_log_includes_chained_cause_on_rail_and_redacts_credentials():
    stream = _capture()

    try:
        try:
            raise ConnectionError("connect failed https://issuer.test/token?token=never-log")
        except ConnectionError as inner:
            raise RuntimeError("outer failure") from inner
    except RuntimeError as outer:
        log_exception("test.failed", outer)

    output = stream.getvalue()
    lines = output.splitlines()
    assert " ERROR " in lines[0]
    assert "test.failed" in lines[0]
    assert "outer failure" in lines[0]
    assert "error_type=RuntimeError" in lines[0]
    assert 'error_chain="RuntimeError <- ConnectionError"' in lines[0]
    assert any(line.startswith(" " * 13 + "│ ") for line in lines[1:])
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
    assert "hello from uvicorn" in output
    assert "uvicorn.error:" in output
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

    text = log_path.read_text(encoding="utf-8")
    assert "file.test" in text
    assert "value=1" in text


def test_color_always_renders_semantic_ansi_and_clean_plain_text():
    stream = _capture(color="always")
    log_event(
        "http.request.finished",
        method="POST",
        status_code=200,
        duration_ms=1500,
        model="test-model",
    )

    output = stream.getvalue()
    assert "\x1b[32m" in output  # INFO / 200 green
    assert "\x1b[33m" in output  # slow duration_ms >= 1000 yellow
    assert "\x1b[0m" in output
    plain = _ANSI_RE.sub("", output)
    assert "http.request.finished" in plain
    assert "method=POST" in plain
    assert "status_code=200" in plain
    assert "duration_ms=1500" in plain
    assert "model=test-model" in plain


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
    assert "file.test" in file_text
    assert "value=1" in file_text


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
    log_event(
        "literal.{event}<red>",
        value="{extra[token]} <red>literal</red>",
        message="{message} <green>hello</green>",
    )

    plain = _ANSI_RE.sub("", stream.getvalue())
    assert "literal.{event}<red>" in plain
    assert 'value="{extra[token]} <red>literal</red>"' in plain
    assert "{message} <green>hello</green>" in plain


def test_content_block_uses_indented_rail():
    stream = _capture(DebugLevel.FULL)
    log_event("content", level="DEBUG", label="meal.result", text="line-1\nline-2")

    header, first_body, second_body = stream.getvalue().splitlines()[-3:]
    assert "content" in header
    assert "label=meal.result" in header
    assert "chars=13" in header
    assert first_body == " " * 13 + "│ line-1"
    assert second_body == " " * 13 + "│ line-2"
