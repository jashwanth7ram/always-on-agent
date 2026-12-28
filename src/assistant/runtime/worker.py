import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from assistant.budget.ledger import balance, period_for
from assistant.channels.telegram import poll
from assistant.core.config import get_settings
from assistant.core.logging import LogEvent
from assistant.runtime.chat import ChatTurn
from assistant.runtime.events import claim_next_event
from assistant.runtime.handlers.base import EventHandler
from assistant.runtime.handlers.registry import get_handler
from assistant.runtime.lifecycle import pause
from assistant.runtime.outbox import enqueue_outbox_message
from assistant.runtime.outbox_worker import outbox_worker_loop
from assistant.runtime.recovery import recover_expired_events, recover_expired_outbox_messages
from assistant.runtime.runs import complete_run, create_run, fail_run, get_active_run
from assistant.runtime.sessions import notices, save_exchange
from assistant.services.jobs import Specialist
from assistant.services.loops import scheduler, upkeep
from assistant.storage.database import AsyncSessionLocal
from assistant.storage.models import Event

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

        is_chat = event.event_type == "chat_message"
        specialist = event.event_type in {"specialist", "followup"}
        registration = get_handler(event.event_type)
        run_type = registration.run_type if registration else "maintenance"
        if specialist:
            run_type = "specialist"
        # Keep an audit record even if there is no handler for this event.
        run = await create_run(
            session,
            event=event,
            run_type="main_agent" if is_chat else run_type,
        )
        event_id, run_id = event.id, run.id
        channel_id, payload = event.channel_id, event.payload

    context = {"worker_id": worker_id, "event_id": event_id, "run_id": run_id}
    logger.info(LogEvent.CLAIMED, extra=context)
    try:
        turn = None
        handler: EventHandler
        if is_chat:
            turn = ChatTurn(AsyncSessionLocal, settings, event_id, run_id, worker_id)
            handler = turn
        elif specialist:
            handler = Specialist(AsyncSessionLocal, settings, event_id, run_id, worker_id)
        elif registration is not None:
            handler = registration.handler
        else:
            raise ValueError("Unsupported event type")
        result = await run_with_lease(
            handler,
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
        logger.warning(LogEvent.FAILED, extra={**context, "error_type": type(exc)})
        return True

    # A failed outbox insert must also roll back completion.
    async with AsyncSessionLocal.begin() as session:
        completed = await complete_run(
            session, event_id=event_id, run_id=run_id, worker_id=worker_id, result=result
        )
        if turn is not None:
            current = await session.get(Event, event_id)
            assert current is not None
            if turn.chat_id is not None:
                await save_exchange(session, current, turn.chat_id, result["text"])
                account = await balance(
                    session, await period_for(session, datetime.now(UTC)), turn.mock
                )
                if account.warning():
                    result = {"text": result["text"] + "\n" + account.warning()}
            extra = await notices(session, current.owner_id)
            if extra:
                result = {"text": result["text"] + "\n" + extra}
            completed.result = result
        if channel_id is not None:
            await enqueue_outbox_message(
                session,
                run=completed,
                channel_id=channel_id,
                payload=result,
                deduplication_key=f"reply:{event_id}",
            )
    logger.info(LogEvent.COMPLETED, extra=context)
    return True


async def worker_loop(worker_id: str, stop: asyncio.Event) -> None:
    logger.info(LogEvent.WORKER_STARTED, extra={"worker_id": worker_id})
    try:
        while not stop.is_set():
            try:
                if not await process_next_event(worker_id):
                    await pause(stop, settings.worker_poll_interval)
            except (SQLAlchemyError, OSError, TimeoutError) as exc:
                logger.error(
                    LogEvent.DATABASE_ERROR, extra={"worker_id": worker_id, "error_type": type(exc)}
                )
                await pause(stop, 5)
            except Exception as exc:
                logger.error(
                    LogEvent.WORKER_ERROR, extra={"worker_id": worker_id, "error_type": type(exc)}
                )
                await pause(stop, 5)
    finally:
        logger.info(LogEvent.WORKER_STOPPED, extra={"worker_id": worker_id})


async def recover_once() -> None:
    """A failure in either queue must leave the other free to recover."""
    try:
        async with AsyncSessionLocal.begin() as session:
            recovered = await recover_expired_events(
                session, max_retries=settings.worker_max_retries, batch_size=100
            )
        if recovered:
            logger.info(LogEvent.RECOVERED, extra={"count": recovered})
    except Exception as exc:
        logger.error(LogEvent.RECOVERY_ERROR, extra={"error_type": type(exc)})

    try:
        async with AsyncSessionLocal.begin() as session:
            uncertain = await recover_expired_outbox_messages(session, batch_size=100)
        if uncertain:
            logger.warning(LogEvent.OUTBOX_RECOVERED, extra={"count": uncertain})
    except Exception as exc:
        logger.error(LogEvent.OUTBOX_RECOVERY_ERROR, extra={"error_type": type(exc)})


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
        group.create_task(scheduler(stop, AsyncSessionLocal))
        if settings.app_env != "testing":
            group.create_task(upkeep(stop, AsyncSessionLocal, settings))
            if settings.telegram_token and settings.telegram_owner_id:
                group.create_task(poll(stop, AsyncSessionLocal, settings))
        group.create_task(outbox_worker_loop(f"outbox-{uuid4()}", stop))
