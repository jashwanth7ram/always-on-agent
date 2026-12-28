import asyncio
import logging

from assistant.core.logging import LogEvent

logger = logging.getLogger(__name__)


async def pause(stop: asyncio.Event, seconds: float) -> None:
    """Sleep until the next poll or wake immediately on shutdown."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        pass


async def stop_workers(
    stop: asyncio.Event,
    task: asyncio.Task[None],
    grace: float = 10,
) -> None:
    stop.set()
    _, pending = await asyncio.wait({task}, timeout=grace)
    if pending:
        logger.warning(LogEvent.TIMEOUT)
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
