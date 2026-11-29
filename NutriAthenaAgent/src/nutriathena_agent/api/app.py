"""Build the HTTP adapter around one explicitly owned RuntimeManager."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..config import RuntimeSettings
from ..execution.ports import MealRunner, RunRepository, TokenVerifier
from ..execution.types import (
    ConflictError,
    NotFoundError,
    ResultExpiredError,
    RunTerminalError,
)
from ..runtime.manager import RuntimeManager
from .middleware import log_request
from .routes import health, run, thread


def create_app(
    *,
    settings: RuntimeSettings | None = None,
    repository: RunRepository | None = None,
    runner: MealRunner | None = None,
    token_verifier: TokenVerifier | None = None,
    start_worker: bool = True,
    artifact_sha256: str | None = None,
) -> FastAPI:
    runtime = RuntimeManager.create(
        settings=settings,
        repository=repository,
        runner=runner,
        token_verifier=token_verifier,
        start_worker=start_worker,
        artifact_sha256=artifact_sha256,
    )
    app = FastAPI(title="NutriAthenaAgent", version="1.0", lifespan=runtime.lifespan)
    app.state.runtime = runtime
    app.middleware("http")(log_request)

    @app.exception_handler(NotFoundError)
    async def handle_not_found(_: Request, error: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(ConflictError)
    async def handle_conflict(_: Request, error: ConflictError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": {"code": error.code}})

    @app.exception_handler(ResultExpiredError)
    async def handle_result_expired(
        _: Request, error: ResultExpiredError
    ) -> JSONResponse:
        return JSONResponse(status_code=410, content={"detail": {"code": error.code}})

    @app.exception_handler(RunTerminalError)
    async def handle_run_terminal(_: Request, error: RunTerminalError) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"detail": {"code": error.code, "status": error.status}},
        )

    for router in (health.router, thread.router, run.router):
        app.include_router(router)
    return app
