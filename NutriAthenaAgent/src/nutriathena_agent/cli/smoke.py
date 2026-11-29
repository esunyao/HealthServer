"""Safe authenticated smoke runner against a deployed HealthMind-compatible Agent."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from ..config import (
    RuntimeSettings,
    SmokeSettings,
    load_runtime_settings,
    load_smoke_settings,
)
from ..integrations.auth import OAuthTokenError, fetch_client_credentials_token
from ..observability import log_event
from ..runtime.artifact import compute_artifact_sha256


def _safe_host(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


class SmokeRunner:
    """Submit once, reconcile ambiguous transport results, and print no meal data."""

    def __init__(
        self,
        runtime_settings: RuntimeSettings,
        smoke_settings: SmokeSettings,
        *,
        artifact_sha256: str | None = None,
    ) -> None:
        self.runtime_settings = runtime_settings
        self.smoke_settings = smoke_settings
        self.artifact_sha256 = artifact_sha256

    async def execute(
        self, *, task_id: str, attempt_id: str, trace_id: str
    ) -> dict[str, object]:
        task = str(UUID(task_id))
        attempt = str(UUID(attempt_id))
        log_event(
            "smoke.started",
            level="INFO",
            base_host=_safe_host(self.smoke_settings.base_url),
            task_id=task,
            attempt_id=attempt,
            trace_id=trace_id,
        )
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            headers = await self._authorize(client)
            await self._ensure_thread(client, headers, task, attempt)
            run = await self._submit_or_reconcile(
                client, headers, task=task, attempt=attempt, trace_id=trace_id
            )
            run_id = run.get("run_id")
            if not isinstance(run_id, str):
                raise RuntimeError("Agent 响应缺少 run_id")
            log_event(
                "smoke.run.submitted",
                level="INFO",
                run_id=run_id,
                status=run.get("status"),
            )
            run = await self._poll_until_terminal(client, headers, run_id, run)
            summary = await self._build_summary(client, headers, run_id, run)
            log_event(
                "smoke.finished",
                level="SUCCESS" if summary.get("status") == "success" else "WARNING",
                run_id=run_id,
                status=summary.get("status"),
                output_status=summary.get("output_status"),
                item_count=summary.get("item_count"),
                error_code=summary.get("error_code"),
            )
            return summary

    async def _authorize(self, client: httpx.AsyncClient) -> dict[str, str]:
        try:
            access_token, _ = await fetch_client_credentials_token(
                token_url=self.smoke_settings.token_url,
                client_id=self.smoke_settings.client_id,
                client_secret=self.smoke_settings.client_secret,
                scope=self.smoke_settings.scope,
                client=client,
            )
        except OAuthTokenError as error:
            if error.status_code is not None and "HTTP" in str(error):
                raise RuntimeError(
                    f"Smoke OAuth 请求失败，HTTP {error.status_code}"
                ) from error
            raise RuntimeError(f"Smoke OAuth 失败：{error}") from error
        return {"Authorization": f"Bearer {access_token}"}

    async def _ensure_thread(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        task: str,
        attempt: str,
    ) -> None:
        response = await client.post(
            f"{self.smoke_settings.base_url}/threads",
            headers=headers,
            json={
                "thread_id": attempt,
                "metadata": {"task_id": task, "attempt_id": attempt},
            },
        )
        if not response.is_success:
            raise RuntimeError(
                f"Agent 创建或复用 thread 失败，HTTP {response.status_code}"
            )
        log_event("smoke.thread.ready", level="INFO", attempt_id=attempt)

    async def _submit_or_reconcile(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        *,
        task: str,
        attempt: str,
        trace_id: str,
    ) -> dict[str, Any]:
        digest = (
            self.artifact_sha256
            if self.artifact_sha256 is not None
            else compute_artifact_sha256()
        )
        body = {
            "assistant_id": self.runtime_settings.assistant_id,
            "input": {"task_id": task, "attempt_id": attempt, "trace_id": trace_id},
            "metadata": {
                "task_id": task,
                "attempt_id": attempt,
                "release_id": str(self.runtime_settings.release_id),
                "artifact_sha256": digest,
            },
            "on_completion": "keep",
        }
        try:
            response = await client.post(
                f"{self.smoke_settings.base_url}/threads/{attempt}/runs",
                headers={**headers, "Idempotency-Key": attempt},
                json=body,
            )
        except httpx.HTTPError:
            # Never issue a second POST after an ambiguous run submission. The
            # list endpoint is the reconciliation source for attempt_id.
            return await self._reconcile_submission(client, headers, attempt)

        if not response.is_success:
            raise RuntimeError(
                f"Agent 创建或复用 run 失败，HTTP {response.status_code}"
            )
        return response.json()

    async def _reconcile_submission(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        attempt: str,
    ) -> dict[str, Any]:
        listed = await client.get(
            f"{self.smoke_settings.base_url}/threads/{attempt}/runs",
            headers=headers,
        )
        if not listed.is_success:
            raise RuntimeError("Run 提交结果不确定，且无法通过 list runs 对账")
        rows = listed.json()
        matching = [row for row in rows if row.get("attempt_id") == attempt]
        if len(matching) != 1:
            raise RuntimeError(
                "Run 提交结果不确定；没有唯一可对账记录，请勿重复创建新 attempt"
            )
        return matching[0]

    async def _poll_until_terminal(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        run_id: str,
        run: dict[str, Any],
    ) -> dict[str, Any]:
        deadline = time.monotonic() + self.smoke_settings.timeout_seconds
        status = run.get("status", "pending")
        while status in {"pending", "running"} and time.monotonic() < deadline:
            await asyncio.sleep(2)
            status_response = await client.get(
                f"{self.smoke_settings.base_url}/runs/{run_id}",
                headers=headers,
            )
            if not status_response.is_success:
                raise RuntimeError(
                    f"Agent 状态查询失败，HTTP {status_response.status_code}"
                )
            run = status_response.json()
            status = run.get("status")
        return run

    async def _build_summary(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        run_id: str,
        run: dict[str, Any],
    ) -> dict[str, object]:
        status = run.get("status")
        summary: dict[str, object] = {
            "run_id": run_id,
            "status": status,
            "assistant_id": run.get("assistant_id"),
            "artifact_sha256": run.get("metadata", {}).get("artifact_sha256"),
        }
        if status == "success":
            result_response = await client.get(
                f"{self.smoke_settings.base_url}/runs/{run_id}/wait?timeout_seconds=1",
                headers=headers,
            )
            if not result_response.is_success:
                raise RuntimeError(
                    f"Agent 结果读取失败，HTTP {result_response.status_code}"
                )
            output = result_response.json().get("output")
            summary["output_status"] = (
                output.get("status", "analysis")
                if isinstance(output, dict)
                else "invalid"
            )
            summary["item_count"] = (
                len(output.get("items", []))
                if isinstance(output, dict) and isinstance(output.get("items"), list)
                else 0
            )
        elif status in {"error", "interrupted"}:
            summary["error_code"] = run.get("error_code")
        else:
            summary["status"] = "still_running"
        return summary


async def run_smoke(
    *, task_id: str, attempt_id: str, trace_id: str
) -> dict[str, object]:
    """Load runtime/smoke settings and execute one authenticated smoke check."""
    runtime_settings = load_runtime_settings()
    smoke_settings = load_smoke_settings(runtime_settings)
    runner = SmokeRunner(runtime_settings, smoke_settings)
    return await runner.execute(
        task_id=task_id, attempt_id=attempt_id, trace_id=trace_id
    )
