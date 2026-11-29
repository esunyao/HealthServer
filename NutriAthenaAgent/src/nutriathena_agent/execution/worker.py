"""Durable PostgreSQL-backed worker with lease heartbeats and fencing tokens."""

from __future__ import annotations

import asyncio
import socket
import time
from contextlib import suppress
from typing import Any
from uuid import uuid4

from ..config import RuntimeSettings
from ..observability import log_context, log_event, log_exception
from .ports import MealRunner, ResultValidator, RunRepository
from .types import RuntimeIdentity, canonical_sha256


class _LeaseHeartbeat:
    """Renew one claimed run lease in the background and signal loss or cancellation."""

    def __init__(
        self,
        repository: RunRepository,
        *,
        run_id: Any,
        owner: str,
        lease_version: int,
        lease_seconds: int,
    ) -> None:
        self._repository = repository
        self._run_id = run_id
        self._owner = owner
        self._lease_version = lease_version
        self._lease_seconds = lease_seconds
        self.lost_lease = asyncio.Event()
        self.cancel_requested = asyncio.Event()
        self._stop = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    def start(self) -> asyncio.Task[None]:
        self.task = asyncio.create_task(
            self._loop(), name=f"agent-lease-{self._run_id}"
        )
        return self.task

    async def stop(self) -> None:
        self._stop.set()
        if self.task is None:
            return
        if not self.task.done():
            self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task

    async def _loop(self) -> None:
        interval = max(1.0, self._lease_seconds / 3)
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
                return
            except TimeoutError:
                pass
            try:
                valid, cancelled = await asyncio.to_thread(
                    self._repository.renew_lease,
                    self._run_id,
                    self._owner,
                    self._lease_version,
                    self._lease_seconds,
                )
            except Exception as exception:
                log_exception(
                    "worker.lease.lost",
                    exception,
                    level="WARNING",
                    reason="heartbeat_failed",
                    lease_version=self._lease_version,
                )
                self.lost_lease.set()
                return
            if not valid:
                log_event(
                    "worker.lease.lost",
                    level="WARNING",
                    reason="invalid_lease",
                    lease_version=self._lease_version,
                )
                self.lost_lease.set()
                return
            if cancelled:
                log_event(
                    "worker.lease.cancelled",
                    level="INFO",
                    lease_version=self._lease_version,
                )
                self.cancel_requested.set()
                return
            log_event(
                "worker.lease.renewed",
                level="DEBUG",
                lease_version=self._lease_version,
                lease_seconds=self._lease_seconds,
            )


class DurableWorker:
    """Poll, claim, execute, heartbeat, and commit fenced terminal states."""

    def __init__(
        self,
        repository: RunRepository,
        settings: RuntimeSettings,
        *,
        artifact_sha256: str,
        runner: MealRunner | None = None,
        result_validator: ResultValidator | None = None,
    ) -> None:
        self.repository = repository
        self.settings = settings
        self.artifact_sha256 = artifact_sha256
        self.identity = RuntimeIdentity(
            release_id=settings.release_id,
            deployment_key=settings.deployment_key,
            assistant_id=settings.assistant_id,
            artifact_sha256=artifact_sha256,
        )
        self.runner = runner
        self._result_validator = result_validator
        self.owner = f"{socket.gethostname()}:{uuid4()}"
        self._stopping = asyncio.Event()
        self._phase = "maintenance"

    async def run_forever(self) -> None:
        log_event(
            "worker.started",
            level="SUCCESS",
            owner=self.owner,
            release_id=str(self.settings.release_id),
            deployment_key=self.settings.deployment_key,
            assistant_id=self.settings.assistant_id,
            artifact_sha256=self.artifact_sha256,
            poll_seconds=self.settings.worker_poll_seconds,
            lease_seconds=self.settings.lease_seconds,
            run_timeout_seconds=self.settings.run_timeout_seconds,
        )
        failure_count = 0
        try:
            while not self._stopping.is_set():
                try:
                    worked = await self.run_once()
                    failure_count = 0
                except asyncio.CancelledError:
                    raise
                except Exception as exception:
                    failure_count += 1
                    self._log_cycle_failure(exception, failure_count)
                    worked = False
                if not worked:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(
                            self._stopping.wait(),
                            timeout=self.settings.worker_poll_seconds,
                        )
        finally:
            log_event("worker.stopped", level="INFO", owner=self.owner)

    async def stop(self) -> None:
        self._stopping.set()

    async def run_once(self) -> bool:
        await self._run_maintenance()
        self._phase = "claim"
        row = await asyncio.to_thread(
            self.repository.claim_pending,
            self.owner,
            self.settings.lease_seconds,
            release_id=self.settings.release_id,
            deployment_key=self.settings.deployment_key,
            assistant_id=self.settings.assistant_id,
            artifact_sha256=self.artifact_sha256,
        )
        if row is None:
            return False
        self._phase = "execute"
        log_event(
            "worker.run.claimed",
            level="INFO",
            run_id=str(row["run_id"]),
            thread_id=str(row.get("thread_id", "")),
            task_id=str(row["task_id"]),
            attempt_id=str(row["attempt_id"]),
            lease_version=row["lease_version"],
        )
        await self._execute(row)
        return True

    async def _run_maintenance(self) -> None:
        self._phase = "maintenance"
        expired_leases = await asyncio.to_thread(
            self.repository.interrupt_expired_leases
        )
        purged_results = await asyncio.to_thread(self.repository.purge_expired_results)
        purged_runs, purged_threads = await asyncio.to_thread(
            self.repository.purge_expired_rows
        )
        if expired_leases or purged_results or purged_runs or purged_threads:
            log_event(
                "worker.maintenance",
                level="DEBUG",
                expired_leases=expired_leases,
                purged_results=purged_results,
                purged_runs=purged_runs,
                purged_threads=purged_threads,
            )

    def _log_cycle_failure(self, exception: Exception, failure_count: int) -> None:
        if failure_count == 1:
            log_exception(
                "worker.cycle.failed",
                exception,
                phase=self._phase,
                failure_count=failure_count,
            )
        else:
            log_event(
                "worker.cycle.failed",
                level="WARNING",
                phase=self._phase,
                failure_count=failure_count,
                error_type=type(exception).__name__,
                error_message=str(exception),
            )

    async def _execute(self, row: dict[str, Any]) -> None:
        run_id = row["run_id"]
        lease_version = row["lease_version"]
        attempt_id = str(row["attempt_id"])
        task_id = str(row["task_id"])
        thread_id = str(row.get("thread_id", ""))
        payload = row.get("request_payload") or {}
        trace_id = (payload.get("input") or {}).get("trace_id", "")
        started = time.perf_counter()

        with log_context(
            trace_id=trace_id or None,
            run_id=str(run_id),
            task_id=task_id,
            attempt_id=attempt_id,
        ):
            log_event(
                "worker.run.started",
                level="INFO",
                thread_id=thread_id,
                lease_version=lease_version,
            )
            if not self.identity.matches(row):
                await self._handle_identity_mismatch(
                    row, run_id, lease_version, thread_id
                )
                return

            result = await self._run_with_heartbeat(
                run_id=run_id,
                lease_version=lease_version,
                task_id=task_id,
                attempt_id=attempt_id,
                trace_id=trace_id,
                started=started,
            )
            if result is None:
                return
            await self._commit_success(run_id, lease_version, result, started)

    async def _handle_identity_mismatch(
        self, row: dict[str, Any], run_id: Any, lease_version: int, thread_id: str
    ) -> None:
        log_event(
            "worker.run.identity_mismatch",
            level="ERROR",
            thread_id=thread_id,
            expected_release_id=str(self.settings.release_id),
            actual_release_id=str(row["release_id"]),
            expected_deployment_key=self.settings.deployment_key,
            actual_deployment_key=row["agent_deployment_key"],
            expected_assistant_id=self.settings.assistant_id,
            actual_assistant_id=row["agent_assistant_id"],
            expected_artifact_sha256=self.artifact_sha256,
            actual_artifact_sha256=row["agent_artifact_sha256"],
        )
        await self._commit_terminal(
            run_id,
            lease_version,
            code="RUN_IDENTITY_MISMATCH",
            message="Run identity does not match this worker.",
            status="error",
        )

    async def _invoke_runner(
        self, *, task_id: str, attempt_id: str, trace_id: str
    ) -> dict[str, object]:
        if self.runner is not None:
            return await self.runner.run(
                task_id=task_id, attempt_id=attempt_id, trace_id=trace_id
            )
        from ..meal.runner import run_meal_analysis

        return await run_meal_analysis(
            task_id=task_id, attempt_id=attempt_id, trace_id=trace_id
        )

    async def _run_with_heartbeat(
        self,
        *,
        run_id: Any,
        lease_version: int,
        task_id: str,
        attempt_id: str,
        trace_id: str,
        started: float,
    ) -> dict[str, object] | None:
        heartbeat = _LeaseHeartbeat(
            self.repository,
            run_id=run_id,
            owner=self.owner,
            lease_version=lease_version,
            lease_seconds=self.settings.lease_seconds,
        )
        analysis_task = asyncio.create_task(
            self._invoke_runner(
                task_id=task_id, attempt_id=attempt_id, trace_id=trace_id
            ),
            name=f"agent-run-{run_id}",
        )
        heartbeat_task = heartbeat.start()
        try:
            done, _ = await asyncio.wait(
                {analysis_task, heartbeat_task},
                timeout=self.settings.run_timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if analysis_task not in done:
                await self._cancel_task(analysis_task)
                await self._handle_incomplete(
                    run_id=run_id,
                    lease_version=lease_version,
                    heartbeat=heartbeat,
                    heartbeat_done=heartbeat_task in done,
                    started=started,
                )
                return None

            try:
                result = analysis_task.result()
            except asyncio.CancelledError:
                raise
            except Exception as exception:
                duration_ms = self._elapsed_ms(started)
                log_event(
                    "worker.run.failed",
                    level="ERROR",
                    error_type=type(exception).__name__,
                    error_message=str(exception),
                    duration_ms=duration_ms,
                )
                log_exception(
                    "worker.run.failed.detail",
                    exception,
                    level="DEBUG",
                    duration_ms=duration_ms,
                )
                await self._commit_terminal(
                    run_id,
                    lease_version,
                    code="AGENT_RUN_FAILED",
                    message="The meal analysis run failed.",
                    status="error",
                )
                return None

            if heartbeat.cancel_requested.is_set():
                log_event(
                    "worker.run.cancelled",
                    level="INFO",
                    duration_ms=self._elapsed_ms(started),
                )
                await self._commit_terminal(
                    run_id,
                    lease_version,
                    code="CANCELLED",
                    message="Cancellation was requested.",
                    status="interrupted",
                )
                return None
            if heartbeat.lost_lease.is_set():
                log_event(
                    "worker.run.lease_lost",
                    level="WARNING",
                    reason="result_discarded",
                    duration_ms=self._elapsed_ms(started),
                )
                return None
            return result
        finally:
            await self._cancel_task(analysis_task)
            await heartbeat.stop()

    async def _handle_incomplete(
        self,
        *,
        run_id: Any,
        lease_version: int,
        heartbeat: _LeaseHeartbeat,
        heartbeat_done: bool,
        started: float,
    ) -> None:
        duration_ms = self._elapsed_ms(started)
        if heartbeat.cancel_requested.is_set():
            log_event("worker.run.cancelled", level="INFO", duration_ms=duration_ms)
            await self._commit_terminal(
                run_id,
                lease_version,
                code="CANCELLED",
                message="Cancellation was requested.",
                status="interrupted",
            )
            return
        if heartbeat.lost_lease.is_set() or heartbeat_done:
            log_event(
                "worker.run.lease_lost",
                level="WARNING",
                reason="heartbeat_stopped",
                duration_ms=duration_ms,
            )
            return
        log_event(
            "worker.run.timed_out",
            level="WARNING",
            timeout_seconds=self.settings.run_timeout_seconds,
            duration_ms=duration_ms,
        )
        await self._commit_terminal(
            run_id,
            lease_version,
            code="AGENT_RUN_TIMEOUT",
            message="The run exceeded its time limit.",
            status="error",
        )

    def _validate_result(self, payload: dict[str, object]) -> dict[str, object]:
        if self._result_validator is not None:
            return self._result_validator(payload)
        from ..meal.contract import validate_meal_result

        return validate_meal_result(payload)

    async def _commit_success(
        self,
        run_id: Any,
        lease_version: int,
        raw_result: dict[str, object],
        started: float,
    ) -> None:
        try:
            normalized = self._validate_result(raw_result)
            digest = canonical_sha256(normalized)
        except asyncio.CancelledError:
            raise
        except Exception as exception:
            log_exception(
                "worker.run.result_invalid",
                exception,
                duration_ms=self._elapsed_ms(started),
            )
            await self._commit_terminal(
                run_id,
                lease_version,
                code="AGENT_RUN_FAILED",
                message="The meal analysis run failed.",
                status="error",
            )
            return

        committed = await asyncio.to_thread(
            self.repository.finish_success,
            run_id,
            self.owner,
            lease_version,
            normalized,
            digest,
        )
        if not committed:
            log_event(
                "worker.run.discarded",
                level="WARNING",
                reason="lease_or_cancellation_changed",
            )
            return
        items = normalized.get("items")
        log_event(
            "worker.run.succeeded",
            level="SUCCESS",
            duration_ms=self._elapsed_ms(started),
            result_status=normalized.get("status", "analysis"),
            item_count=len(items) if isinstance(items, list) else 0,
        )

    async def _commit_terminal(
        self,
        run_id: Any,
        lease_version: int,
        *,
        code: str,
        message: str,
        status: str,
    ) -> None:
        committed = await asyncio.to_thread(
            self.repository.finish_terminal,
            run_id,
            self.owner,
            lease_version,
            status=status,
            error_code=code,
            error_message=message,
        )
        if not committed:
            log_event(
                "worker.run.discarded",
                level="WARNING",
                reason="terminal_update_ignored",
                error_code=code,
            )

    @staticmethod
    async def _cancel_task(task: asyncio.Task[Any]) -> None:
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await task

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return int((time.perf_counter() - started) * 1000)
