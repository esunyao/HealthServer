"""Run coordination independent of HTTP and PostgreSQL adapters."""

from __future__ import annotations

import asyncio
from typing import Any, NoReturn
from uuid import UUID

from ..observability import log_event
from .ports import RunRepository
from .types import (
    ConflictError,
    NotFoundError,
    ResultExpiredError,
    RunSubmission,
    RunTerminalError,
    RuntimeIdentity,
    canonical_sha256,
)


class RunService:
    """Coordinate attempt-bound threads, idempotent runs, waits, and cancellation."""

    def __init__(self, repository: RunRepository, identity: RuntimeIdentity) -> None:
        self.repository = repository
        self.identity = identity

    @staticmethod
    def _raise_conflict(
        event: str, code: str, *, cause: Exception | None = None, **fields: Any
    ) -> NoReturn:
        log_event(event, level="WARNING", error_code=code, **fields)
        if cause is not None:
            raise ConflictError(code, code=code) from cause
        raise ConflictError(code, code=code)

    def _validate_run_identity(
        self, thread_id: UUID, command: RunSubmission, idempotency_key: str
    ) -> None:
        if (
            command.task_id != command.metadata_task_id
            or command.attempt_id != command.metadata_attempt_id
            or thread_id != command.attempt_id
            or idempotency_key != str(command.attempt_id)
        ):
            self._raise_conflict(
                "run.identity_conflict",
                "RUN_IDENTITY_CONFLICT",
                thread_id=str(thread_id),
                task_id=str(command.task_id),
                attempt_id=str(command.attempt_id),
            )
        if command.assistant_id != self.identity.assistant_id:
            self._raise_conflict(
                "run.identity_conflict",
                "ASSISTANT_ID_MISMATCH",
                thread_id=str(thread_id),
                requested_assistant_id=command.assistant_id,
            )
        if command.release_id != self.identity.release_id:
            self._raise_conflict(
                "run.identity_conflict",
                "RELEASE_ID_MISMATCH",
                thread_id=str(thread_id),
                requested_release_id=str(command.release_id),
            )
        if command.artifact_sha256 != self.identity.artifact_sha256:
            self._raise_conflict(
                "run.identity_conflict",
                "ARTIFACT_DIGEST_MISMATCH",
                thread_id=str(thread_id),
                requested_artifact_sha256=command.artifact_sha256,
            )

    async def create_thread(
        self, thread_id: UUID, task_id: UUID, attempt_id: UUID | None = None
    ) -> dict[str, Any]:
        resolved_attempt = attempt_id or thread_id
        if thread_id != resolved_attempt:
            self._raise_conflict(
                "thread.identity_conflict",
                "THREAD_IDENTITY_CONFLICT",
                thread_id=str(thread_id),
                task_id=str(task_id),
                attempt_id=str(resolved_attempt),
            )
        try:
            row = await asyncio.to_thread(
                self.repository.create_thread, thread_id, task_id, resolved_attempt
            )
        except ConflictError as exception:
            self._raise_conflict(
                "thread.identity_conflict",
                "THREAD_IDENTITY_CONFLICT",
                cause=exception,
                thread_id=str(thread_id),
                task_id=str(task_id),
                attempt_id=str(resolved_attempt),
            )
        log_event(
            "thread.ready",
            level="INFO",
            thread_id=str(row["thread_id"]),
            task_id=str(row["task_id"]),
            attempt_id=str(row["attempt_id"]),
        )
        return row

    async def get_thread(self, thread_id: UUID) -> dict[str, Any]:
        row = await asyncio.to_thread(self.repository.get_thread, thread_id)
        if row is None:
            raise NotFoundError("Thread not found")
        return row

    async def create_run(
        self, thread_id: UUID, command: RunSubmission, idempotency_key: str
    ) -> dict[str, Any]:
        self._validate_run_identity(thread_id, command, idempotency_key)
        request_hash = canonical_sha256(command.payload)
        try:
            row, created = await asyncio.to_thread(
                self.repository.submit_run,
                thread_id=thread_id,
                task_id=command.task_id,
                attempt_id=command.attempt_id,
                release_id=command.release_id,
                request_payload=command.payload,
                request_sha256=request_hash,
                requested_assistant_id=command.assistant_id,
                requested_artifact_sha256=command.artifact_sha256,
                deployment_key=self.identity.deployment_key,
                assistant_id=self.identity.assistant_id,
                artifact_sha256=self.identity.artifact_sha256,
            )
        except ConflictError as exception:
            code = (
                "IDEMPOTENCY_CONFLICT"
                if exception.code == "IDEMPOTENCY_CONFLICT"
                else "THREAD_IDENTITY_CONFLICT"
            )
            self._raise_conflict(
                "run.identity_conflict",
                code,
                cause=exception,
                thread_id=str(thread_id),
                task_id=str(command.task_id),
                attempt_id=str(command.attempt_id),
            )
        log_event(
            "run.submitted",
            level="INFO",
            run_id=str(row["run_id"]),
            thread_id=str(row["thread_id"]),
            task_id=str(row["task_id"]),
            attempt_id=str(row["attempt_id"]),
            created=created,
            status=row["status"],
        )
        return row

    async def list_runs(self, thread_id: UUID) -> list[dict[str, Any]]:
        thread = await asyncio.to_thread(self.repository.get_thread, thread_id)
        if thread is None:
            raise NotFoundError("Thread not found")
        return await asyncio.to_thread(self.repository.list_runs, thread_id)

    async def get_run(self, run_id: UUID) -> dict[str, Any]:
        row = await asyncio.to_thread(self.repository.get_run, run_id)
        if row is None:
            raise NotFoundError("Run not found")
        return row

    async def wait_run(
        self, run_id: UUID, timeout_seconds: int = 120
    ) -> dict[str, Any]:
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while True:
            row = await asyncio.to_thread(self.repository.get_run, run_id)
            if row is None:
                raise NotFoundError("Run not found")
            if row["status"] == "success":
                if row["result_payload"] is None:
                    raise ResultExpiredError()
                return {"output": row["result_payload"]}
            if row["status"] in {"error", "interrupted"}:
                raise RunTerminalError(code=row["error_code"], status=row["status"])
            if asyncio.get_running_loop().time() >= deadline:
                return {"status": row["status"], "run_id": str(row["run_id"])}
            await asyncio.sleep(0.25)

    async def cancel_run(self, run_id: UUID) -> dict[str, Any]:
        row = await asyncio.to_thread(self.repository.request_cancel, run_id)
        if row is None:
            raise NotFoundError("Run not found")
        log_event(
            "run.cancel_requested",
            level="INFO",
            run_id=str(row["run_id"]),
            status=row["status"],
        )
        return row
