# Step 8M — Start and stop the assistant with FastAPI

This is a reference for manual implementation. Only lifecycle.py is new. The other four listings include your existing code. Keep any edits you make after this snapshot.

Start one Uvicorn process for the local assistant. Each server process creates its own worker group. Once migrations are applied and PostgreSQL is available, run this from the project root.

```bash
UV_PROJECT_ENVIRONMENT="$HOME/venvs/always-on-agent" uv run --locked uvicorn assistant.api.main:app --host 127.0.0.1 --port 8000
```

On startup, FastAPI starts the group in the background. A shared stop signal wakes idle loops. On Ctrl+C each loop stops starting new iterations. Active work gets up to ten seconds before cancellation is requested. Cleanup may take longer. Cancellation cannot undo a console write already running in a thread. Unconfirmed deliveries go through the existing lease recovery process.

The health endpoint checks whether the server responds. Readiness checks the database and the worker group task. A running task does not guarantee every job succeeds.

## src/assistant/runtime/lifecycle.py

```python
import asyncio
import logging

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
        logger.warning("Grace period expired. Cancelling workers.")
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
```

## src/assistant/runtime/outbox_worker.py

```python
import asyncio
import logging
from typing import Any

from assistant.core.config import get_settings
from assistant.runtime.lifecycle import pause
from assistant.runtime.outbox import (
    claim_next_outbox_message,
    fail_outbox_message,
    mark_outbox_sent,
    mark_outbox_unknown,
)
from assistant.storage.database import AsyncSessionLocal
from assistant.storage.models import Channel


logger = logging.getLogger(__name__)

settings = get_settings()


class DeliveryRejected(Exception):
    """The destination or payload is invalid."""


class RetryableDeliveryError(Exception):
    """The sender confirmed nothing was delivered."""


async def deliver(
    channel: Channel | None,
    payload: dict[str, Any],
) -> None:

    if channel is None or not channel.is_active:
        raise DeliveryRejected("Inactive or missing channel")

    if channel.channel_type != "cli":
        raise DeliveryRejected("Unsupported channel")

    text = payload.get("text") if isinstance(payload, dict) else None

    if not isinstance(text, str) or not text.strip():
        raise DeliveryRejected("Invalid reply")

    await asyncio.to_thread(
        print,
        f"Assistant: {text}",
        flush=True,
    )


async def process_next_outbox_message(
    worker_id: str,
) -> bool:

    # Transaction 1: Claim the outgoing message.
    async with AsyncSessionLocal.begin() as session:
        message = await claim_next_outbox_message(
            session,
            worker_id=worker_id,
            lease_seconds=settings.worker_lease_seconds,
        )

        if message is None:
            return False

        channel = await session.get(
            Channel,
            message.channel_id,
        )

        payload = message.payload

        claim = dict(
            message_id=message.id,
            worker_id=worker_id,
            attempt_number=message.attempts,
        )

    # Deliver outside the database transaction.
    try:
        async with asyncio.timeout(settings.worker_lease_seconds / 2):
            await deliver(channel, payload)

    # Case 1: Confirmed delivery failure.
    except (
        DeliveryRejected,
        RetryableDeliveryError,
    ) as exc:
        async with AsyncSessionLocal.begin() as session:
            await fail_outbox_message(
                session,
                **claim,
                max_retries=settings.worker_max_retries,
                retryable=isinstance(
                    exc,
                    RetryableDeliveryError,
                ),
            )

    # Case 2: Uncertain delivery outcome.
    except Exception as exc:
        logger.warning(
            "Unconfirmed delivery %s: %s",
            message.id,
            type(exc).__name__,
        )

        async with AsyncSessionLocal.begin() as session:
            await mark_outbox_unknown(
                session,
                **claim,
            )

    # Case 3: Successful delivery.
    else:
        async with AsyncSessionLocal.begin() as session:
            await mark_outbox_sent(
                session,
                **claim,
            )

    return True


async def outbox_worker_loop(worker_id: str, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            if not await process_next_outbox_message(worker_id):
                await pause(stop, settings.worker_poll_interval)
        except Exception as exc:
            logger.error("Outbox worker %s: %s", worker_id, type(exc).__name__)
            await pause(stop, 5)
```

## src/assistant/runtime/worker.py

```python
import asyncio
import logging
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from assistant.runtime.outbox_worker import outbox_worker_loop
from assistant.core.config import get_settings
from assistant.runtime.lifecycle import pause
from assistant.storage.database import AsyncSessionLocal
from assistant.runtime.events import claim_next_event
from assistant.runtime.handlers.base import EventHandler
from assistant.runtime.handlers.registry import get_handler
from assistant.runtime.outbox import enqueue_outbox_message
from assistant.runtime.recovery import recover_expired_events, recover_expired_outbox_messages
from assistant.runtime.runs import complete_run, create_run, fail_run, get_active_run

logger = logging.getLogger(__name__)
settings = get_settings()


async def run_with_lease(
    handler: EventHandler,
    payload: dict[str, Any],
    *,
    event_id: UUID,
    run_id: UUID,
    worker_id: str,
) -> dict[str, Any]:
    """Renew ownership in short transactions while a slow handler runs."""
    task = asyncio.create_task(handler(payload))
    lease = settings.worker_lease_seconds
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=lease / 3)
            if done:
                return task.result()
            async with AsyncSessionLocal.begin() as session:
                event, _ = await get_active_run(
                    session, event_id=event_id, run_id=run_id, worker_id=worker_id
                )
                now = await session.scalar(select(func.clock_timestamp()))
                event.lease_expires_at = now + timedelta(seconds=lease)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def process_next_event(worker_id: str) -> bool:
    """Return False when the queue has no eligible work."""
    async with AsyncSessionLocal.begin() as session:
        event = await claim_next_event(
            session, worker_id=worker_id, lease_seconds=settings.worker_lease_seconds
        )
        if event is None:
            return False

        registration = get_handler(event.event_type)
        # Keep an audit record even if there is no handler for this event.
        run = await create_run(
            session,
            event=event,
            run_type=registration.run_type if registration else "maintenance",
        )
        event_id, run_id = event.id, run.id
        channel_id, payload = event.channel_id, event.payload

    logger.info("Worker %s claimed event %s", worker_id, event_id)
    try:
        if registration is None:
            raise ValueError("Unsupported event type")
        result = await run_with_lease(
            registration.handler,
            payload,
            event_id=event_id,
            run_id=run_id,
            worker_id=worker_id,
        )
    except Exception as exc:
        async with AsyncSessionLocal.begin() as session:
            await fail_run(
                session,
                event_id=event_id,
                run_id=run_id,
                worker_id=worker_id,
                error_message=type(exc).__name__,
                max_retries=settings.worker_max_retries,
                retryable=not isinstance(exc, ValueError),
            )
        logger.warning("Worker %s failed event %s: %s", worker_id, event_id, type(exc).__name__)
        return True

    # A failed outbox insert must also roll back completion.
    async with AsyncSessionLocal.begin() as session:
        completed = await complete_run(
            session, event_id=event_id, run_id=run_id, worker_id=worker_id, result=result
        )
        if channel_id is not None:
            await enqueue_outbox_message(
                session,
                run=completed,
                channel_id=channel_id,
                payload=result,
                deduplication_key=f"reply:{event_id}",
            )
    logger.info("Worker %s completed event %s", worker_id, event_id)
    return True


async def worker_loop(worker_id: str, stop: asyncio.Event) -> None:
    logger.info("Worker %s started", worker_id)
    try:
        while not stop.is_set():
            try:
                if not await process_next_event(worker_id):
                    await pause(stop, settings.worker_poll_interval)
            except (SQLAlchemyError, OSError, TimeoutError) as exc:
                logger.error("Worker %s database error: %s", worker_id, type(exc).__name__)
                await pause(stop, 5)
            except Exception as exc:
                logger.error("Worker %s unexpected error: %s", worker_id, type(exc).__name__)
                await pause(stop, 5)
    finally:
        logger.info("Worker %s stopped", worker_id)


async def recover_once() -> None:
    """A failure in either queue must leave the other free to recover."""
    try:
        async with AsyncSessionLocal.begin() as session:
            recovered = await recover_expired_events(
                session, max_retries=settings.worker_max_retries, batch_size=100
            )
        if recovered:
            logger.info("Recovered %s expired events", recovered)
    except Exception as exc:
        logger.error("Event recovery failed: %s", type(exc).__name__)

    try:
        async with AsyncSessionLocal.begin() as session:
            uncertain = await recover_expired_outbox_messages(session, batch_size=100)
        if uncertain:
            logger.warning("Marked %s expired deliveries as UNKNOWN", uncertain)
    except Exception as exc:
        logger.error("Outbox recovery failed: %s", type(exc).__name__)


async def recovery_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        await recover_once()
        await pause(stop, 10)


async def run_workers(stop: asyncio.Event | None = None) -> None:
    if stop is None:
        stop = asyncio.Event()

    async with asyncio.TaskGroup() as group:
        for _ in range(settings.worker_concurrency):
            group.create_task(worker_loop(f"worker-{uuid4()}", stop))
        group.create_task(recovery_loop(stop))
        group.create_task(outbox_worker_loop(f"outbox-{uuid4()}", stop))
```

## src/assistant/api/main.py

```python
import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from assistant.api.health import health_router
from assistant.core.config import get_settings
from assistant.runtime.lifecycle import stop_workers
from assistant.runtime.worker import run_workers
from assistant.storage.database import engine

settings = get_settings()


logger = logging.getLogger("uvicorn.error")


def report_exit(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("Worker group failed: %s", type(error).__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    stop = asyncio.Event()
    task = asyncio.create_task(run_workers(stop), name="assistant-workers")
    task.add_done_callback(report_exit)
    app.state.worker_task = task
    app.state.stop = stop
    logger.info("Started assistant workers")
    try:
        yield
    finally:
        try:
            await stop_workers(stop, task)
        finally:
            await engine.dispose()
            logger.info("Assistant shutdown complete")


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="An always-on personal AI assistant powered by LangGraph.",
    debug=settings.debug,
    lifespan=lifespan,
)
app.include_router(health_router)
```

## src/assistant/api/health.py

```python
import asyncio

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
async def readiness(request: Request, db: AsyncSession = Depends(get_db)) -> dict[str, str]:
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
```

