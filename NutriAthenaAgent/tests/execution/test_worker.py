from __future__ import annotations

import asyncio
import io
from uuid import UUID, uuid4

import pytest

from nutriathena_agent.observability import DebugLevel, LogFormat, configure_logging
from nutriathena_agent.integrations.mcp import McpSetupError
from nutriathena_agent.config import RuntimeSettings
from nutriathena_agent.execution.worker import DurableWorker

_RELEASE_ID = UUID("33333333-3333-4333-8333-333333333333")
_ARTIFACT_SHA256 = "a" * 64


def _settings(**overrides) -> RuntimeSettings:
    values = dict(
        host="127.0.0.1", port=8101, database_url="unused",
        oauth_issuer="https://issuer.test", oauth_jwks_url="https://issuer.test/jwks",
        oauth_audience="aud", oauth_client_id="client", oauth_scope="scope",
        release_id=_RELEASE_ID, deployment_key="deployment-test", assistant_id="assistant-test",
        worker_poll_seconds=0.1, lease_seconds=3, run_timeout_seconds=5,
    )
    values.update(overrides)
    return RuntimeSettings(**values)


def _pending_row() -> dict[str, object]:
    return {
        "run_id": uuid4(),
        "task_id": uuid4(),
        "attempt_id": uuid4(),
        "lease_version": 1,
        "request_payload": {"input": {"trace_id": "trace-test"}},
        "release_id": _RELEASE_ID,
        "agent_deployment_key": "deployment-test",
        "agent_assistant_id": "assistant-test",
        "agent_artifact_sha256": _ARTIFACT_SHA256,
    }


class FakeRepository:
    def __init__(self, row: dict[str, object], *, renew_result=(True, False)):
        self.row = row
        self.renew_result = renew_result
        self.finished_success = []
        self.finished_terminal = []
        self.claimed = False
        self.claim_identity = None

    def interrupt_expired_leases(self):
        return 0

    def purge_expired_results(self):
        return 0

    def purge_expired_rows(self):
        return 0, 0

    def claim_pending(
        self,
        owner,
        lease_seconds,
        *,
        release_id,
        deployment_key,
        assistant_id,
        artifact_sha256,
    ):
        self.claim_identity = (release_id, deployment_key, assistant_id, artifact_sha256)
        if self.claimed:
            return None
        self.claimed = True
        self.row["lease_owner"] = owner
        return self.row

    def renew_lease(self, run_id, owner, version, lease_seconds):
        return self.renew_result

    def finish_success(self, *args):
        self.finished_success.append(args)
        return True

    def finish_terminal(self, run_id, owner, version, **kwargs):
        self.finished_terminal.append((run_id, owner, version, kwargs))
        return True


class SuccessfulRunner:
    def __init__(self):
        self.started = asyncio.Event()
        self.cancelled = False

    async def run(self, *, task_id, attempt_id, trace_id):
        self.started.set()
        return {
            "overall_confidence": 0.9,
            "items": [
                {
                    "name": "苹果",
                    "weight_grams": 120,
                    "confidence": 0.9,
                    "nutrients": [{"code": "ENERGY_KCAL", "value": 62}],
                }
            ],
        }


class FailingRunner:
    async def run(self, *, task_id, attempt_id, trace_id):
        del task_id, attempt_id, trace_id
        try:
            raise ConnectionError("connect failed https://issuer.test/token?token=never-log")
        except ConnectionError as inner:
            raise McpSetupError("HealthMind MCP read failed", stage="oauth") from inner


class BlockingRunner:
    def __init__(self):
        self.started = asyncio.Event()
        self.was_cancelled = False

    async def run(self, *, task_id, attempt_id, trace_id):
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.was_cancelled = True
            raise


def test_worker_validates_contract_and_commits_only_through_current_lease():
    row = _pending_row()
    repository = FakeRepository(row)
    runner = SuccessfulRunner()
    settings = _settings(lease_seconds=10)
    worker = DurableWorker(repository, settings, artifact_sha256=_ARTIFACT_SHA256, runner=runner)
    assert asyncio.run(worker.run_once())
    assert repository.claim_identity == (
        settings.release_id,
        settings.deployment_key,
        settings.assistant_id,
        _ARTIFACT_SHA256,
    )
    assert len(repository.finished_success) == 1
    result = repository.finished_success[0][-2]
    assert result["items"][0]["name"] == "苹果"
    assert repository.finished_terminal == []


def test_worker_stops_model_call_if_lease_is_lost():
    async def scenario():
        row = _pending_row()
        repository = FakeRepository(row, renew_result=(False, False))
        runner = BlockingRunner()
        worker = DurableWorker(repository, _settings(lease_seconds=3), artifact_sha256=_ARTIFACT_SHA256, runner=runner)
        run_once = asyncio.create_task(worker.run_once())
        await asyncio.wait_for(runner.started.wait(), timeout=1)
        await asyncio.wait_for(run_once, timeout=2)
        assert runner.was_cancelled
        assert repository.finished_success == []
        assert repository.finished_terminal == []

    asyncio.run(scenario())


def test_worker_cancels_model_call_without_claiming_timeout_when_heartbeat_fails():
    class UnavailableRepository(FakeRepository):
        def renew_lease(self, run_id, owner, version, lease_seconds):
            raise RuntimeError("private database connection detail")

    async def scenario():
        row = _pending_row()
        repository = UnavailableRepository(row)
        runner = BlockingRunner()
        worker = DurableWorker(repository, _settings(lease_seconds=3), artifact_sha256=_ARTIFACT_SHA256, runner=runner)
        run_once = asyncio.create_task(worker.run_once())
        await asyncio.wait_for(runner.started.wait(), timeout=1)
        await asyncio.wait_for(run_once, timeout=2)
        assert runner.was_cancelled
        assert repository.finished_success == []
        assert repository.finished_terminal == []

    asyncio.run(scenario())


def test_worker_honors_cancel_request_and_timeout_without_leaking_exception_text():
    async def cancellation_scenario():
        row = _pending_row()
        repository = FakeRepository(row, renew_result=(True, True))
        runner = BlockingRunner()
        worker = DurableWorker(repository, _settings(lease_seconds=3), artifact_sha256=_ARTIFACT_SHA256, runner=runner)
        await worker.run_once()
        assert runner.was_cancelled
        assert repository.finished_terminal[0][-1]["status"] == "interrupted"
        assert repository.finished_terminal[0][-1]["error_code"] == "CANCELLED"

    asyncio.run(cancellation_scenario())

    async def timeout_scenario():
        row = _pending_row()
        repository = FakeRepository(row, renew_result=(True, False))
        runner = BlockingRunner()
        worker = DurableWorker(
            repository,
            _settings(run_timeout_seconds=0.05, lease_seconds=10),
            artifact_sha256=_ARTIFACT_SHA256,
            runner=runner,
        )
        await worker._execute({**row, "lease_owner": worker.owner})
        assert runner.was_cancelled
        assert repository.finished_terminal[0][-1]["status"] == "error"
        assert repository.finished_terminal[0][-1]["error_code"] == "AGENT_RUN_TIMEOUT"

    asyncio.run(timeout_scenario())


@pytest.mark.parametrize(
    ("identity_field", "wrong_value"),
    [
        ("release_id", UUID("44444444-4444-4444-8444-444444444444")),
        ("agent_deployment_key", "deployment-old"),
        ("agent_assistant_id", "assistant-old"),
        ("agent_artifact_sha256", "b" * 64),
    ],
)
def test_worker_terminates_identity_mismatch_before_runner(identity_field, wrong_value):
    row = _pending_row()
    row[identity_field] = wrong_value
    repository = FakeRepository(row)
    runner = SuccessfulRunner()
    worker = DurableWorker(repository, _settings(), artifact_sha256=_ARTIFACT_SHA256, runner=runner)

    asyncio.run(worker._execute(row))

    assert not runner.started.is_set()
    assert repository.finished_success == []
    assert repository.finished_terminal[0][-1] == {
        "status": "error",
        "error_code": "RUN_IDENTITY_MISMATCH",
        "error_message": "Run identity does not match this worker.",
    }
    assert row[identity_field] == wrong_value


def test_worker_run_failure_logs_cause_chain_and_context():
    stream = io.StringIO()
    configure_logging(
        DebugLevel.TRACE,
        sink=stream,
        log_format=LogFormat.TEXT,
        level="DEBUG",
        file_path=None,
        color="never",
        force=True,
    )
    row = _pending_row()
    repository = FakeRepository(row)
    worker = DurableWorker(
        repository,
        _settings(),
        artifact_sha256=_ARTIFACT_SHA256,
        runner=FailingRunner(),
    )

    asyncio.run(worker._execute({**row, "lease_owner": worker.owner}))

    output = stream.getvalue()
    assert "[ERROR] worker | worker.run.failed" in output
    assert "McpSetupError" in output
    assert "ConnectionError" in output
    assert "direct cause" in output
    assert f"run={row['run_id']}" in output
    assert f"task={row['task_id']}" in output
    assert f"attempt={row['attempt_id']}" in output
    assert "issuer.test" not in output
    assert "never-log" not in output
    assert repository.finished_terminal[0][-1]["error_code"] == "AGENT_RUN_FAILED"


def test_worker_run_success_logs_success_level():
    stream = io.StringIO()
    configure_logging(
        DebugLevel.OFF,
        sink=stream,
        log_format=LogFormat.TEXT,
        level="INFO",
        file_path=None,
        color="never",
        force=True,
    )
    row = _pending_row()
    repository = FakeRepository(row)
    worker = DurableWorker(
        repository,
        _settings(),
        artifact_sha256=_ARTIFACT_SHA256,
        runner=SuccessfulRunner(),
    )

    asyncio.run(worker._execute({**row, "lease_owner": worker.owner}))

    output = stream.getvalue()
    assert "[SUCCESS] worker | worker.run.succeeded" in output
    assert "result_status=analysis" in output
    assert f"run={row['run_id']}" in output


def test_worker_loop_recovers_from_maintenance_failures_and_stops_after_one_run():
    class FlakyRepository(FakeRepository):
        maintenance_calls = 0

        def interrupt_expired_leases(self):
            self.maintenance_calls += 1
            if self.maintenance_calls <= 2:
                raise RuntimeError("test maintenance unavailable")
            return 0

    async def scenario():
        repository = FlakyRepository(_pending_row())
        runner = SuccessfulRunner()
        worker = DurableWorker(
            repository,
            _settings(worker_poll_seconds=0.001),
            artifact_sha256=_ARTIFACT_SHA256,
            runner=runner,
        )
        loop_task = asyncio.create_task(worker.run_forever())
        try:
            await asyncio.wait_for(runner.started.wait(), timeout=1)
            await worker.stop()
            await asyncio.wait_for(loop_task, timeout=1)
        finally:
            if not loop_task.done():
                loop_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await loop_task

        assert repository.maintenance_calls >= 3
        assert len(repository.finished_success) == 1
        assert repository.finished_terminal == []

    asyncio.run(scenario())


def test_worker_does_not_replay_a_completed_claim():
    async def scenario():
        repository = FakeRepository(_pending_row())
        worker = DurableWorker(
            repository,
            _settings(),
            artifact_sha256=_ARTIFACT_SHA256,
            runner=SuccessfulRunner(),
        )

        assert await worker.run_once()
        assert not await worker.run_once()
        assert len(repository.finished_success) == 1
        assert repository.finished_terminal == []

    asyncio.run(scenario())


def test_worker_rejects_invalid_output_before_success_commit():
    class InvalidRunner:
        async def run(self, *, task_id, attempt_id, trace_id):
            return {"items": "invalid result"}

    repository = FakeRepository(_pending_row())
    worker = DurableWorker(
        repository,
        _settings(),
        artifact_sha256=_ARTIFACT_SHA256,
        runner=InvalidRunner(),
    )

    assert asyncio.run(worker.run_once())
    assert repository.finished_success == []
    assert repository.finished_terminal[0][-1] == {
        "status": "error",
        "error_code": "AGENT_RUN_FAILED",
        "error_message": "The meal analysis run failed.",
    }
