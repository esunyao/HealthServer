"""Transport-independent identities, canonical hashing, and execution errors."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping
from uuid import UUID


def canonical_json(value: Any) -> str:
    """Serialize a JSON value deterministically for hashing and idempotency checks."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class ExecutionError(RuntimeError):
    """Base domain error translated at the transport boundary."""


class ConflictError(ExecutionError):
    """A requested identity or idempotency key conflicts with existing state."""

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message or (code or "CONFLICT"))
        self.code = code or (message or "CONFLICT")


class NotFoundError(ExecutionError):
    """A requested thread or run does not exist."""


class ResultExpiredError(ExecutionError):
    """A succeeded run's result payload has passed its retention window."""

    code = "RESULT_EXPIRED"

    def __init__(self) -> None:
        super().__init__(self.code)


class RunTerminalError(ExecutionError):
    """A waited run ended in error or interrupted state."""

    def __init__(self, *, code: str | None, status: str) -> None:
        super().__init__(f"{status}:{code or ''}")
        self.code = code
        self.status = status


@dataclass(frozen=True)
class RuntimeIdentity:
    release_id: UUID
    deployment_key: str
    assistant_id: str
    artifact_sha256: str

    def matches(self, row: Mapping[str, Any]) -> bool:
        return (
            str(row["release_id"]) == str(self.release_id)
            and row["agent_deployment_key"] == self.deployment_key
            and row["agent_assistant_id"] == self.assistant_id
            and str(row["agent_artifact_sha256"]).strip() == self.artifact_sha256
        )


@dataclass(frozen=True)
class RunSubmission:
    assistant_id: str
    task_id: UUID
    attempt_id: UUID
    metadata_task_id: UUID
    metadata_attempt_id: UUID
    release_id: UUID
    artifact_sha256: str
    payload: dict[str, Any]
