import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.storage.database import get_db

health_router = APIRouter(tags=["Health"])


@health_router.get("/health")
async def health_check() -> dict[str, str]:
    return {"status": "healthy"}


@health_router.get("/ready")
async def readiness(
    request: Request, db: Annotated[AsyncSession, Depends(get_db)]
) -> dict[str, str]:
    state = request.app.state
    if state.stop.is_set() or state.worker_task.done():
        raise HTTPException(status_code=503, detail="Workers unavailable")

    try:
        async with asyncio.timeout(3):
            await db.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError, TimeoutError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc

    return {"status": "ready", "database": "connected"}
