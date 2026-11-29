"""Runtime package; keep package import lightweight so paths/artifact stay dependency-free."""

from __future__ import annotations

from typing import Any

from .artifact import compute_artifact_sha256
from .paths import MIGRATIONS_ROOT, MODULE_ROOT, PACKAGE_ROOT, SKILLS_ROOT

__all__ = [
    "RuntimeManager",
    "migrate_database",
    "compute_artifact_sha256",
    "PACKAGE_ROOT",
    "MODULE_ROOT",
    "SKILLS_ROOT",
    "MIGRATIONS_ROOT",
]


def __getattr__(name: str) -> Any:
    if name in {"RuntimeManager", "migrate_database"}:
        from . import manager

        return getattr(manager, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
