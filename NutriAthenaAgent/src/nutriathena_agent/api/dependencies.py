"""Runtime, authorization, and service dependencies of the HTTP adapter."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ..execution.service import RunService
from ..integrations.auth import AuthenticationError
from ..runtime.manager import RuntimeManager

_bearer = HTTPBearer(auto_error=False)


def get_runtime(request: Request) -> RuntimeManager:
    return request.app.state.runtime


async def authorize(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Security(_bearer),
) -> dict[str, Any]:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=401,
            detail="Bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return await get_runtime(request).token_verifier.verify(credentials.credentials)
    except AuthenticationError as exception:
        raise HTTPException(
            status_code=401,
            detail="Invalid service access token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exception


def get_service(request: Request) -> RunService:
    return get_runtime(request).service
