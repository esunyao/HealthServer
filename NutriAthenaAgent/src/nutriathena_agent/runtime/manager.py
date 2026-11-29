"""Unified runtime composition, resource ownership, health checks, and migrations."""

from __future__ import annotations

import asyncio
import time
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, AsyncIterator

from ..config import RuntimeSettings, load_runtime_settings
from ..execution.ports import MealRunner, RunRepository, TokenVerifier as TokenVerifierPort
from ..execution.service import RunService
from ..execution.types import RuntimeIdentity
from ..execution.worker import DurableWorker
from ..integrations.auth import TokenVerifier
from ..meal.contract import validate_meal_result
from ..meal.runner import LangChainMealRunner
from ..observability import log_event, log_exception
from ..storage import Repository, apply_migrations
from .artifact import compute_artifact_sha256


class RuntimeManager:
    """Own runtime components, database/worker lifetimes, and liveness probe state."""

    def __init__(
        self,
        *,
        settings: RuntimeSettings,
        repository: RunRepository,
        token_verifier: TokenVerifierPort,
        identity: RuntimeIdentity,
        service: RunService,
        worker: DurableWorker | None,
        owns_repository: bool,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.token_verifier = token_verifier
        self.identity = identity
        self.service = service
        self.worker = worker
        self.owns_repository = owns_repository
        self._health_failure_logged = False

    @classmethod
    def create(
        cls,
        *,
        settings: RuntimeSettings | None = None,
        repository: RunRepository | None = None,
        runner: MealRunner | None = None,
        token_verifier: TokenVerifierPort | None = None,
        start_worker: bool = True,
        artifact_sha256: str | None = None,
    ) -> RuntimeManager:
        """Compose runtime dependencies explicitly without opening network/DB resources."""
        resolved_settings = (
            settings if settings is not None else load_runtime_settings()
        )
        owns_repository = repository is None
        resolved_repository = (
            repository
            if repository is not None
            else Repository(
                resolved_settings.database_url,
                row_retention_days=resolved_settings.row_retention_days,
                result_retention_hours=resolved_settings.result_retention_hours,
            )
        )
        resolved_verifier = (
            token_verifier
            if token_verifier is not None
            else TokenVerifier(resolved_settings)
        )
        digest = (
            artifact_sha256
            if artifact_sha256 is not None
            else compute_artifact_sha256()
        )
        identity = RuntimeIdentity(
            release_id=resolved_settings.release_id,
            deployment_key=resolved_settings.deployment_key,
            assistant_id=resolved_settings.assistant_id,
            artifact_sha256=digest,
        )
        service = RunService(resolved_repository, identity)
        worker = (
            DurableWorker(
                resolved_repository,
                resolved_settings,
                artifact_sha256=digest,
                runner=runner if runner is not None else LangChainMealRunner(),
                result_validator=validate_meal_result,
            )
            if start_worker
            else None
        )
        return cls(
            settings=resolved_settings,
            repository=resolved_repository,
            token_verifier=resolved_verifier,
            identity=identity,
            service=service,
            worker=worker,
            owns_repository=owns_repository,
        )

    @asynccontextmanager
    async def lifespan(self, _app: Any = None) -> AsyncIterator[None]:
        """Manage startup, partial-startup rollback, and graceful shutdown."""
        async with AsyncExitStack() as stack:
            if self.owns_repository:
                stack.push_async_callback(asyncio.to_thread, self.repository.close)
                started = time.perf_counter()
                try:
                    await asyncio.to_thread(self.repository.open)
                    await asyncio.to_thread(self.repository.assert_schema_ready)
                except Exception as exception:
                    log_exception("service.database.failed", exception)
                    raise
                log_event(
                    "service.database.ready",
                    level="SUCCESS",
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )
            if self.worker is not None:
                task = asyncio.create_task(
                    self.worker.run_forever(), name="nutriathena-agent-worker"
                )
                stack.push_async_callback(self._stop_worker, self.worker, task)
            log_event(
                "service.started",
                level="SUCCESS",
                host=self.settings.host,
                port=self.settings.port,
                worker=self.worker is not None,
            )
            try:
                yield
            finally:
                log_event("service.stopping", level="INFO")
        self._health_failure_logged = False
        log_event("service.stopped", level="INFO")

    async def check_health(self) -> bool:
        """Probe database liveness and deduplicate repeated failure warnings."""
        try:
            ready = await asyncio.to_thread(self.repository.health_check)
        except Exception as exception:
            if not self._health_failure_logged:
                self._health_failure_logged = True
                log_exception("healthz.database_unavailable", exception, level="WARNING")
            else:
                log_event(
                    "healthz.database_unavailable",
                    level="DEBUG",
                    error_type=type(exception).__name__,
                )
            return False

        if not ready:
            if not self._health_failure_logged:
                self._health_failure_logged = True
                log_event(
                    "healthz.database_unavailable",
                    level="WARNING",
                    message="Database health check returned false",
                )
            return False

        self._health_failure_logged = False
        return True

    @staticmethod
    async def _stop_worker(worker: DurableWorker, task: asyncio.Task[None]) -> None:
        try:
            await worker.stop()
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exception:
                log_exception("worker.shutdown.failed", exception)


def migrate_database(database_url: str) -> list[str]:
    """Apply explicit versioned SQL migrations; never invoked during HTTP startup."""
    repository = Repository(database_url)
    try:
        repository.open()
        return apply_migrations(repository.pool)
    finally:
        repository.close()
