"""Unauthenticated database liveness endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ...runtime.manager import RuntimeManager
from ..dependencies import get_runtime

router = APIRouter()


@router.get("/healthz", include_in_schema=False)
async def healthz(
    runtime: RuntimeManager = Depends(get_runtime),
) -> dict[str, str]:
    if not await runtime.check_health():
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {"status": "ok"}
