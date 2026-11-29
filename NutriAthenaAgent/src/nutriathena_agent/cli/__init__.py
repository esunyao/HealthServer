"""CLI entry points with lazy re-exports to keep startup lightweight."""

from __future__ import annotations

from typing import Any

__all__ = ["ExitCode", "main", "build_parser", "SmokeRunner", "run_smoke"]


def __getattr__(name: str) -> Any:
    if name in {"ExitCode", "main"}:
        from . import commands

        return getattr(commands, name)
    if name == "build_parser":
        from .parser import build_parser

        return build_parser
    if name in {"SmokeRunner", "run_smoke"}:
        from . import smoke

        return getattr(smoke, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
