import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from assistant.api.health import health_router
from assistant.core.config import get_settings
from assistant.core.logging import LogEvent, configure_logging
from assistant.runtime.lifecycle import stop_workers
from assistant.runtime.worker import run_workers
from assistant.services.sites import router as sites_router
from assistant.storage.database import engine

settings = get_settings()


logger = logging.getLogger(__name__)


def report_exit(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error(LogEvent.GROUP_FAILED, extra={"error_type": type(error)})


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging(settings.log_level)
    stop = asyncio.Event()
    task = asyncio.create_task(run_workers(stop), name="assistant-workers")
    task.add_done_callback(report_exit)
    app.state.worker_task = task
    app.state.stop = stop
    logger.info(LogEvent.STARTED)
    try:
        yield
    finally:
        try:
            await stop_workers(stop, task)
        finally:
            await engine.dispose()
            logger.info(LogEvent.STOPPED)


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="An always-on personal AI assistant powered by LangGraph.",
    debug=settings.debug,
    lifespan=lifespan,
)
app.include_router(health_router)
app.include_router(sites_router)
