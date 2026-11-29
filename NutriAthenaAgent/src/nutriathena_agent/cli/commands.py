"""Table-driven CLI command dispatcher without eager network configuration."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Callable
from enum import IntEnum

from ..config import (
    load_logging_settings,
    load_migration_settings,
    load_runtime_settings,
)
from ..examples.basic_graph import DEFAULT_TEXT, run as run_graph
from ..examples.simple_agent import run as run_agent
from ..observability import configure_logging, log_event, log_exception
from .parser import build_parser


class ExitCode(IntEnum):
    OK = 0
    FAILED = 2
    TIMEOUT = 3


def _cmd_graph(args: argparse.Namespace) -> int:
    run_graph(args.text)
    return ExitCode.OK


def _cmd_agent(args: argparse.Namespace) -> int:
    run_agent(args.question)
    return ExitCode.OK


def _cmd_migrate(_args: argparse.Namespace) -> int:
    from ..runtime.manager import migrate_database

    try:
        settings = load_migration_settings()
        applied = migrate_database(settings.database_url)
    except Exception as exception:
        log_exception("migration.failed", exception)
        return ExitCode.FAILED
    print(json.dumps({"applied": applied}, ensure_ascii=False, separators=(",", ":")))
    return ExitCode.OK


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from ..api import create_app

    try:
        debug_override = getattr(args, "debug", None)
        settings = load_runtime_settings(debug_override=debug_override)
        log_settings = load_logging_settings(debug_override=settings.debug_level)
        configure_logging(settings=log_settings, intercept_stdlib=True, force=True)
        log_event(
            "service.starting",
            level="INFO",
            host=settings.host,
            port=settings.port,
            release_id=str(settings.release_id),
            deployment_key=settings.deployment_key,
            assistant_id=settings.assistant_id,
        )
        app = create_app(settings=settings)
        uvicorn.run(
            app,
            host=settings.host,
            port=settings.port,
            log_config=None,
            access_log=False,
        )
    except Exception as exception:
        log_exception("service.failed", exception)
        return ExitCode.FAILED
    return ExitCode.OK


def _cmd_meal(args: argparse.Namespace) -> int:
    from ..meal.runner import run_meal_analysis

    try:
        result = asyncio.run(
            run_meal_analysis(
                task_id=args.task_id,
                attempt_id=args.attempt_id,
                trace_id=args.trace_id,
                debug_override=getattr(args, "debug", None),
            )
        )
    except Exception as exception:
        log_exception(
            "cli.meal.failed",
            exception,
            trace_id=args.trace_id,
            task_id=args.task_id,
            attempt_id=args.attempt_id,
        )
        return ExitCode.FAILED
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return ExitCode.OK


def _cmd_smoke(args: argparse.Namespace) -> int:
    from .smoke import run_smoke

    try:
        result = asyncio.run(
            run_smoke(
                task_id=args.task_id,
                attempt_id=args.attempt_id,
                trace_id=args.trace_id,
            )
        )
    except Exception as exception:
        log_exception("smoke.failed", exception)
        return ExitCode.FAILED
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    if result.get("status") == "success" and result.get("output_status") == "analysis":
        return ExitCode.OK
    return (
        ExitCode.FAILED
        if result.get("status") in {"error", "interrupted", "success"}
        else ExitCode.TIMEOUT
    )


_HANDLERS: dict[str, Callable[[argparse.Namespace], int]] = {
    "graph": _cmd_graph,
    "agent": _cmd_agent,
    "migrate": _cmd_migrate,
    "serve": _cmd_serve,
    "meal": _cmd_meal,
    "smoke": _cmd_smoke,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        log_settings = load_logging_settings(debug_override=getattr(args, "debug", None))
        configure_logging(settings=log_settings)
    except Exception as exception:
        configure_logging()
        log_exception("cli.logging.failed", exception)
        return ExitCode.FAILED
    handler = _HANDLERS.get(args.command)
    if handler is None:
        return ExitCode.FAILED
    return int(handler(args))


__all__ = ["ExitCode", "main", "build_parser", "DEFAULT_TEXT"]
