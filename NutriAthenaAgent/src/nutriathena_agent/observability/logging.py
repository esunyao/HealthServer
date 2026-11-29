"""Loguru sinks, context binding, lifecycle events and stdlib interception."""

from __future__ import annotations

import logging as stdlib_logging
import os
import sys
import threading
from pathlib import Path
from typing import Any

from loguru import logger

from ..runtime.paths import MODULE_ROOT
from .formatting import ENTRY_KEY, RecordFormatter, resolve_color
from .levels import (
    LOG_COLOR_ENV,
    LOG_FILE_ENV,
    LOG_FORMAT_ENV,
    LOG_LEVEL_ENV,
    DebugLevel,
    LogFormat,
    LoggingConfig,
    parse_debug_level,
    parse_log_format,
    parse_log_level,
)

_UNSET = object()
_NOISY_LOGGERS = (
    "httpx",
    "httpcore",
    "mcp",
    "openai",
    "langchain",
    "langchain_core",
    "langgraph",
    "psycopg",
    "psycopg_pool",
    "urllib3",
)
_STDLIB_NAMES = (
    "",
    "uvicorn",
    "uvicorn.error",
    "uvicorn.asgi",
    "uvicorn.access",
    *_NOISY_LOGGERS,
)


def _enable_windows_console(stream: Any) -> Any:
    if (
        sys.platform != "win32"
        or stream is not sys.stderr
        or sys.stderr is not sys.__stderr__
    ):
        return stream
    try:
        from colorama import just_fix_windows_console

        just_fix_windows_console()
    except Exception:
        return stream
    return sys.stderr


def _resolve_file(value: Any, *, default: str | None = None) -> Path | None:
    if value is _UNSET:
        value = default if default is not None else os.environ.get(LOG_FILE_ENV, "").strip()
    if value in (None, ""):
        return None
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else MODULE_ROOT / path


class InterceptHandler(stdlib_logging.Handler):
    """Route stdlib records through the same patch and renderer as application logs."""

    def __init__(self, manager: LoggingManager | None = None) -> None:
        super().__init__()
        self._manager = manager

    def emit(self, record: stdlib_logging.LogRecord) -> None:
        manager = self._manager or _MANAGER
        manager.emit_stdlib(record)


class LoggingManager:
    """Own Loguru sinks, record preparation, and stdlib logging interception state."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._renderer = RecordFormatter(LogFormat.TEXT, content=False)
        self._configured = False
        self._handler_ids: list[int] = []
        self._default_handler_removed = False
        self._full_warning_emitted = False
        self._interception_saved: (
            dict[str, tuple[list[stdlib_logging.Handler], int, bool]] | None
        ) = None
        # A local patch leaves the application's global Loguru patcher untouched.
        self._logger = logger.patch(self._patch_record)

    def _patch_record(self, record: dict[str, Any]) -> None:
        self._renderer.prepare(record)

    def log_event(
        self,
        event: str,
        *,
        level: str = "INFO",
        message: str = "",
        _depth: int = 1,
        **fields: Any,
    ) -> None:
        try:
            entry = {
                "event": event,
                "fields": {
                    key: value for key, value in fields.items() if value is not None
                },
            }
            self._logger.bind(**{ENTRY_KEY: entry}).opt(depth=_depth).log(
                level, str(message or "")
            )
        except Exception:
            # Logging must never fail a meal run or the worker loop.
            pass

    def log_exception(
        self,
        event: str,
        exception: BaseException,
        *,
        level: str = "ERROR",
        message: str | None = None,
        _depth: int = 1,
        **fields: Any,
    ) -> None:
        try:
            entry = {
                "event": event,
                "exception": exception,
                "default_exception_message": message is None,
                "fields": {
                    key: value for key, value in fields.items() if value is not None
                },
            }
            self._logger.bind(**{ENTRY_KEY: entry}).opt(depth=_depth).log(
                level, str(message or "")
            )
        except Exception:
            pass

    def emit_stdlib(self, record: stdlib_logging.LogRecord) -> None:
        try:
            try:
                level: str | int = logger.level(record.levelname).name
            except ValueError:
                level = record.levelno
            entry = {
                "origin": (record.name, record.funcName, record.lineno),
                "level": str(level),
                "exception": record.exc_info[1] if record.exc_info else None,
            }
            self._logger.bind(**{ENTRY_KEY: entry}).opt(depth=1).log(
                level, record.getMessage()
            )
        except Exception:
            pass

    def _install_stdlib_interception(self) -> None:
        if self._interception_saved is not None:
            return
        self._interception_saved = {}
        for name in _STDLIB_NAMES:
            target = stdlib_logging.getLogger(name)
            self._interception_saved[name] = (
                list(target.handlers),
                target.level,
                target.propagate,
            )
        root = stdlib_logging.getLogger()
        root.handlers = [InterceptHandler(self)]
        root.setLevel(stdlib_logging.INFO)
        for name in ("uvicorn", "uvicorn.error", "uvicorn.asgi", "uvicorn.access"):
            target = stdlib_logging.getLogger(name)
            target.handlers = []
            target.propagate = name != "uvicorn.access"
            target.setLevel(stdlib_logging.INFO)
        for name in _NOISY_LOGGERS:
            stdlib_logging.getLogger(name).setLevel(stdlib_logging.WARNING)

    def _restore_stdlib_interception(self) -> None:
        if self._interception_saved is not None:
            for name, (handlers, level, propagate) in self._interception_saved.items():
                target = stdlib_logging.getLogger(name)
                target.handlers = handlers
                target.setLevel(level)
                target.propagate = propagate
        self._interception_saved = None

    def _remove_owned_handlers(self) -> None:
        for handler_id in self._handler_ids:
            try:
                logger.remove(handler_id)
            except ValueError:
                pass
        self._handler_ids.clear()

    def configure(
        self,
        debug_level: DebugLevel | str | None = None,
        *,
        settings: LoggingConfig | None = None,
        sink: Any = None,
        log_format: Any = _UNSET,
        level: Any = _UNSET,
        file_path: Any = _UNSET,
        color: Any = _UNSET,
        intercept_stdlib: bool = False,
        force: bool = False,
    ) -> None:
        """Install owned sinks idempotently, with color decided per sink by Loguru."""
        with self._lock:
            if self._configured and not force:
                if intercept_stdlib:
                    self._install_stdlib_interception()
                return

            effective_debug = (
                settings.debug_level
                if debug_level is None and settings is not None
                else (DebugLevel.OFF if debug_level is None else debug_level)
            )
            parsed_debug = parse_debug_level(effective_debug)
            raw_format = (
                (
                    settings.format
                    if settings is not None
                    else os.environ.get(LOG_FORMAT_ENV, "text")
                )
                if log_format is _UNSET
                else log_format
            )
            selected_format = parse_log_format(raw_format)
            raw_level = (
                (
                    settings.level
                    if settings is not None
                    else os.environ.get(LOG_LEVEL_ENV, "INFO")
                )
                if level is _UNSET
                else level
            )
            selected_level = parse_log_level(raw_level)
            if parsed_debug is not DebugLevel.OFF:
                selected_level = "DEBUG"

            selected_file = _resolve_file(
                file_path,
                default=settings.file if settings is not None else None,
            )
            target_sink = sys.stderr if sink is None else sink
            raw_color = (
                (
                    settings.color
                    if settings is not None
                    else os.environ.get(LOG_COLOR_ENV, "auto")
                )
                if color is _UNSET
                else color
            )
            requested_color = resolve_color(raw_color, target_sink)
            selected_color = selected_format is LogFormat.TEXT and requested_color
            if selected_color:
                target_sink = _enable_windows_console(target_sink)

            self._remove_owned_handlers()
            if not self._default_handler_removed:
                self._default_handler_removed = True
                try:
                    logger.remove(0)
                except ValueError:
                    pass

            self._renderer = RecordFormatter(
                selected_format, content=parsed_debug is DebugLevel.FULL
            )
            sink_options = {
                "format": self._renderer,
                "level": selected_level,
                "diagnose": False,
                "backtrace": False,
                "enqueue": False,
            }
            self._handler_ids.append(
                logger.add(target_sink, colorize=selected_color, **sink_options)
            )
            if selected_file is not None:
                try:
                    selected_file.parent.mkdir(parents=True, exist_ok=True)
                    self._handler_ids.append(
                        logger.add(
                            str(selected_file),
                            rotation="10 MB",
                            retention="7 days",
                            encoding="utf-8",
                            colorize=False,
                            **sink_options,
                        )
                    )
                except Exception as exception:
                    self.log_event(
                        "logging.file_sink.failed",
                        level="WARNING",
                        message=f"无法启用日志文件 {selected_file}: {type(exception).__name__}",
                    )

            self._configured = True
            if parsed_debug is DebugLevel.FULL and not self._full_warning_emitted:
                self._full_warning_emitted = True
                self.log_event(
                    "logging.full_mode",
                    level="WARNING",
                    message="NUTRIATHENA_DEBUG=full：将输出模型输入输出与工具返回，仅限本地开发使用",
                )
            if intercept_stdlib:
                self._install_stdlib_interception()

    def reset(self) -> None:
        """Remove only owned sinks and restore the stdlib state captured at install."""
        with self._lock:
            self._remove_owned_handlers()
            self._restore_stdlib_interception()
            self._configured = False
            self._renderer = RecordFormatter(LogFormat.TEXT, content=False)
            self._full_warning_emitted = False


_MANAGER = LoggingManager()


def log_context(**values: Any) -> Any:
    """Bind nested trace/run/task/attempt fields, isolated across tasks and threads."""
    return logger.contextualize(
        **{key: value for key, value in values.items() if value not in (None, "")}
    )


def log_event(
    event: str, *, level: str = "INFO", message: str = "", **fields: Any
) -> None:
    _MANAGER.log_event(event, level=level, message=message, _depth=2, **fields)


def log_exception(
    event: str,
    exception: BaseException,
    *,
    level: str = "ERROR",
    message: str | None = None,
    **fields: Any,
) -> None:
    _MANAGER.log_exception(
        event, exception, level=level, message=message, _depth=2, **fields
    )


def configure_logging(
    debug_level: DebugLevel | str | None = None,
    *,
    settings: LoggingConfig | None = None,
    sink: Any = None,
    log_format: Any = _UNSET,
    level: Any = _UNSET,
    file_path: Any = _UNSET,
    color: Any = _UNSET,
    intercept_stdlib: bool = False,
    force: bool = False,
) -> None:
    """Install owned sinks on the default application LoggingManager."""
    _MANAGER.configure(
        debug_level,
        settings=settings,
        sink=sink,
        log_format=log_format,
        level=level,
        file_path=file_path,
        color=color,
        intercept_stdlib=intercept_stdlib,
        force=force,
    )


def reset_logging() -> None:
    """Reset the default application LoggingManager."""
    _MANAGER.reset()
