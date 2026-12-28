# Steps 8J and 8K — How a message becomes a queued reply

Imagine you type **Hello**. Once the input channel has saved that message, your assistant has an event of type `user_message` with a payload of `{"text": "Hello"}`. These steps take it from there to a saved reply.

## What happens to your message

1. **The worker claims it.** PostgreSQL lets one worker claim the event while other workers skip the locked row. The worker creates a run for this attempt in the same transaction. If either write fails, neither sticks.
2. **The registry chooses the code.** It maps `user_message` to the echo handler and the run type `echo`. When you add LangGraph later, you can change that mapping and keep the queue logic. An unsupported event gets a failed maintenance run so you can see why it stopped.
3. **The handler returns a result.** It produces `{"text": "Echo: Hello"}` locally. The worker has already closed the claim transaction. A slow handler gets a renewal every third of the lease period, provided it still owns that run. With a 60-second lease that means every 20 seconds. If the worker dies, renewals stop and recovery can take over.
4. **The worker saves the outcome.** It completes the run and event and queues a reply for the originating channel in one transaction. A failed insert rolls back completion. A channel-less event saves its result without a reply. The stable reply key uses the event ID so retries refer to the same reply.
5. **Delivery comes next.** A queued reply is still pending. Step 8L will send it. These steps make no model requests.

## What happens when things break

- Empty messages and unsupported types fail permanently. Other handler exceptions are eligible for bounded retries. The database stores the exception type without the raw exception message.
- The retry delay varies from 80% to 100% of the capped backoff. The first delay is 4–5 seconds. Varying the wait keeps many failed jobs from all retrying at once.
- An expired event can be retried. An expired delivery becomes `UNKNOWN` because it might already have reached the user. Each recovery job has its own transaction, so either can succeed independently.
- The worker sleeps when idle and backs off after database errors. Cancellation also stops the active handler. The database can recover its claim after expiry.
- A lease protects database ownership. Future handlers that call external services will still need duplicate protection for those external actions.

## Complete source at this step

Read the handler files and worker first. The supporting files below show the full code for claims, run history, retries, recovery and outbox operations. These are separate modules, already installed in the project tree. This document is a snapshot. Edit the Python files when making future changes.

### [handlers/base.py](../src/assistant/runtime/handlers/base.py)

```python
from typing import Any, Protocol


class EventHandler(Protocol):
    """Accept an event payload and return a JSON-compatible result."""

    async def __call__(self, payload: dict[str, Any]) -> dict[str, Any]: ...
```

### [handlers/echo.py](../src/assistant/runtime/handlers/echo.py)

```python
from typing import Any


async def echo_handler(payload: dict[str, Any]) -> dict[str, Any]:
    """Exercise the message pipeline locally without a model request."""
    message = payload.get("text")
    if not isinstance(message, str) or not message.strip():
        raise ValueError("Invalid message payload")
    return {"text": f"Echo: {message}"}
```

### [handlers/registry.py](../src/assistant/runtime/handlers/registry.py)

```python
from dataclasses import dataclass

from .base import EventHandler
from .echo import echo_handler


@dataclass(frozen=True)
class HandlerRegistration:
    run_type: str
    handler: EventHandler


HANDLERS = {
    "user_message": HandlerRegistration(run_type="echo", handler=echo_handler),
}


def get_handler(event_type: str) -> HandlerRegistration | None:
    return HANDLERS.get(event_type)
```

### [worker.py](../src/assistant/runtime/worker.py)

```python
import asyncio
import logging
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from assistant.core.config import get_settings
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


async def worker_loop(worker_id: str) -> None:
    logger.info("Worker %s started", worker_id)
    try:
        while True:
            try:
                if not await process_next_event(worker_id):
                    await asyncio.sleep(settings.worker_poll_interval)
            except (SQLAlchemyError, OSError, TimeoutError) as exc:
                logger.error("Worker %s database error: %s", worker_id, type(exc).__name__)
                await asyncio.sleep(5)
            except Exception as exc:
                logger.error("Worker %s unexpected error: %s", worker_id, type(exc).__name__)
                await asyncio.sleep(5)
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


async def recovery_loop() -> None:
    while True:
        await recover_once()
        await asyncio.sleep(10)


async def run_workers() -> None:
    async with asyncio.TaskGroup() as group:
        for _ in range(settings.worker_concurrency):
            group.create_task(worker_loop(f"worker-{uuid4()}"))
        group.create_task(recovery_loop())
```

### [events.py](../src/assistant/runtime/events.py)

```python
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.storage.models import Event
from datetime import timedelta
from sqlalchemy import func, select

from assistant.storage.enums import EventStatus


async def enqueue_event(
    session: AsyncSession,
    *,
    owner_id: UUID,
    channel_id: UUID | None,
    event_type: str,
    source: str,
    payload: dict[str, Any],
    deduplication_key: str,
) -> tuple[Event, bool]:

    stmt = (
        insert(Event)
        .values(
            owner_id=owner_id,
            channel_id=channel_id,
            event_type=event_type,
            source=source,
            payload=payload,
            deduplication_key=deduplication_key,
        )
        .on_conflict_do_nothing(index_elements=[Event.deduplication_key])
        .returning(Event)
    )
    result = await session.execute(stmt)
    event = result.scalar_one_or_none()
    # if event not present in the DB
    if event is not None:
        return event, True

    # if event already present in the DB
    stmt = select(Event).where(Event.deduplication_key == deduplication_key)
    result = await session.execute(stmt)
    existing_event = result.scalar_one()
    return existing_event, False


async def claim_next_event(
    session: AsyncSession,
    *,
    worker_id: str,
    lease_seconds: int,
) -> Event | None:
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    stmt = (
        select(Event, func.now())
        .where(
            Event.status.in_(
                [
                    EventStatus.PENDING,
                    EventStatus.RETRY_SCHEDULED,
                ]
            ),
            Event.available_at <= func.now(),
        )
        .order_by(
            Event.available_at,
            Event.created_at,
            Event.id,
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    result = await session.execute(stmt)
    row = result.one_or_none()
    if row is None:
        return None
    event, db_now = row
    event.status = EventStatus.PROCESSING
    event.claimed_by = worker_id
    event.lease_expires_at = db_now + timedelta(seconds=lease_seconds)
    event.attempts += 1
    await session.flush()
    return event
```

### [runs.py](../src/assistant/runtime/runs.py)

```python
import random
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import timedelta
from assistant.storage.enums import EventStatus, RunStatus
from assistant.storage.models import Event, Run


async def create_run(
    session: AsyncSession,
    *,
    event: Event,
    run_type: str,
) -> Run:
    """Create an execution record for a claimed event."""

    if event.status != EventStatus.PROCESSING:
        raise ValueError("Event must be in PROCESSING status")

    if event.attempts <= 0:
        raise ValueError("Event attempts must be greater than zero")

    run = Run(
        event_id=event.id,
        run_type=run_type,
        attempt_number=event.attempts,
    )

    session.add(run)
    await session.flush()

    return run


async def get_active_run(
    session: AsyncSession,
    *,
    event_id: UUID,
    run_id: UUID,
    worker_id: str,
) -> tuple[Event, Run]:
    """Lock and validate an active event and its current run."""

    event = await session.scalar(
        select(Event)
        .where(Event.id == event_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    if event is None:
        raise ValueError("Event not found")

    run = await session.scalar(
        select(Run)
        .where(Run.id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    if run is None:
        raise ValueError("Run not found")

    if event.status != EventStatus.PROCESSING:
        raise ValueError("Event is not processing")

    if run.status != RunStatus.RUNNING:
        raise ValueError("Run is not running")

    if run.event_id != event.id:
        raise ValueError("Run does not belong to this event")

    if run.attempt_number != event.attempts:
        raise ValueError("Run belongs to a previous attempt")

    if event.claimed_by != worker_id:
        raise ValueError("Worker does not own this event")

    db_now = await session.scalar(select(func.clock_timestamp()))

    if event.lease_expires_at is None or event.lease_expires_at <= db_now:
        raise ValueError("Event lease has expired")

    return event, run


async def complete_run(
    session: AsyncSession,
    *,
    event_id: UUID,
    run_id: UUID,
    worker_id: str,
    result: dict[str, Any],
) -> Run:
    """Complete an active run and its associated event."""

    event, run = await get_active_run(
        session,
        event_id=event_id,
        run_id=run_id,
        worker_id=worker_id,
    )

    db_now = await session.scalar(select(func.clock_timestamp()))

    # Complete the run.
    run.status = RunStatus.COMPLETED
    run.result = result
    run.finished_at = db_now
    run.error_message = None

    # Complete the event.
    event.status = EventStatus.COMPLETED

    # Release the processing lease.
    event.claimed_by = None
    event.lease_expires_at = None

    await session.flush()

    return run


def calculate_retry_delay(attempt_number: int) -> int:
    """Calculate exponential backoff capped at 300 seconds."""

    if attempt_number <= 0:
        raise ValueError("Attempt number must be positive")

    base_delay = 5
    max_delay = 300

    return min(
        base_delay * (2 ** min(attempt_number - 1, 6)),
        max_delay,
    )


def retry_delay_with_jitter(attempt_number: int) -> float:
    """Spread retries over the final 20% of the capped backoff window."""
    cap = calculate_retry_delay(attempt_number)
    return random.uniform(0.8 * cap, cap)


async def fail_run(
    session: AsyncSession,
    *,
    event_id: UUID,
    run_id: UUID,
    worker_id: str,
    error_message: str,
    max_retries: int,
    retryable: bool = True,
) -> Run:
    """Record a failed run and schedule an eligible retry."""

    if max_retries < 0:
        raise ValueError("max_retries cannot be negative")

    event, run = await get_active_run(
        session,
        event_id=event_id,
        run_id=run_id,
        worker_id=worker_id,
    )

    db_now = await session.scalar(select(func.clock_timestamp()))

    # Record the failed execution.
    run.status = RunStatus.FAILED
    run.error_message = error_message
    run.finished_at = db_now
    run.result = None

    # Decide whether another attempt is allowed.
    if retryable and event.attempts <= max_retries:
        delay = retry_delay_with_jitter(event.attempts)

        event.status = EventStatus.RETRY_SCHEDULED
        event.available_at = db_now + timedelta(seconds=delay)

    else:
        event.status = EventStatus.FAILED

    # Release worker ownership.
    event.claimed_by = None
    event.lease_expires_at = None

    await session.flush()

    return run
```

### [outbox.py](../src/assistant/runtime/outbox.py)

```python
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.runtime.runs import retry_delay_with_jitter
from assistant.storage.enums import OutboxStatus, RunStatus
from assistant.storage.models import Event, Outbox, Run


async def enqueue_outbox_message(
    session: AsyncSession,
    *,
    run: Run,
    channel_id: UUID,
    payload: dict[str, Any],
    deduplication_key: str,
) -> tuple[Outbox, bool]:
    """Queue an outgoing message for a completed run."""

    # Step 1: Validate the run.
    if run.status != RunStatus.COMPLETED:
        raise ValueError("Only completed runs can queue messages")

    # Step 2: Validate the destination.
    event = await session.get(Event, run.event_id)

    if event is None:
        raise ValueError("Event not found")

    if event.channel_id != channel_id:
        raise ValueError("Channel does not match the originating event")

    # Step 3: Validate the deduplication key.
    if not deduplication_key.strip():
        raise ValueError("Deduplication key cannot be empty")

    # Step 4: Prepare the outgoing message.
    stmt = (
        insert(Outbox)
        .values(
            run_id=run.id,
            channel_id=channel_id,
            payload=payload,
            deduplication_key=deduplication_key,
        )
        .on_conflict_do_nothing(index_elements=[Outbox.deduplication_key])
        .returning(Outbox)
    )

    # Step 5: Execute the insertion.
    result = await session.execute(stmt)

    message = result.scalar_one_or_none()

    # Step 6: Return newly created message.
    if message is not None:
        return message, True

    # Step 7: Retrieve an existing message.
    stmt = select(Outbox).where(Outbox.deduplication_key == deduplication_key)

    result = await session.execute(stmt)

    existing_message = result.scalar_one()

    # Step 8: Detect accidental key reuse.
    if (
        existing_message.run_id != run.id
        or existing_message.channel_id != channel_id
        or existing_message.payload != payload
    ):
        raise ValueError("Deduplication key belongs to a different message")

    return existing_message, False


async def claim_next_outbox_message(
    session: AsyncSession,
    *,
    worker_id: str,
    lease_seconds: int,
) -> Outbox | None:

    if lease_seconds <= 0:
        raise ValueError("Lease duration must be positive")
    stmt = (
        select(Outbox)
        .where(
            Outbox.status.in_(
                [
                    OutboxStatus.PENDING,
                    OutboxStatus.RETRY_SCHEDULED,
                ]
            ),
            Outbox.available_at <= func.now(),
        )
        .order_by(
            Outbox.available_at,
            Outbox.created_at,
            Outbox.id,
        )
        .limit(1)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )

    message = await session.scalar(stmt)

    if message is None:
        return None
    db_now = await session.scalar(select(func.clock_timestamp()))

    message.status = OutboxStatus.SENDING
    message.claimed_by = worker_id

    message.lease_expires_at = db_now + timedelta(seconds=lease_seconds)

    message.attempts += 1

    await session.flush()

    return message


async def get_active_outbox_message(
    session: AsyncSession,
    *,
    message_id: UUID,
    worker_id: str,
    attempt_number: int,
) -> Outbox:

    message = await session.scalar(
        select(Outbox)
        .where(Outbox.id == message_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    if message is None:
        raise ValueError("Message not found")

    if message.status != OutboxStatus.SENDING:
        raise ValueError("Message is not being sent")

    if message.claimed_by != worker_id:
        raise ValueError("Worker ownership mismatch")

    if message.attempts != attempt_number:
        raise ValueError("Stale delivery attempt")
    db_now = await session.scalar(select(func.clock_timestamp()))

    if message.lease_expires_at is None or message.lease_expires_at <= db_now:
        raise ValueError("Delivery lease expired")

    return message


async def mark_outbox_sent(
    session: AsyncSession,
    *,
    message_id: UUID,
    worker_id: str,
    attempt_number: int,
) -> Outbox:

    message = await get_active_outbox_message(
        session,
        message_id=message_id,
        worker_id=worker_id,
        attempt_number=attempt_number,
    )

    db_now = await session.scalar(select(func.clock_timestamp()))

    message.status = OutboxStatus.SENT
    message.sent_at = db_now

    message.claimed_by = None
    message.lease_expires_at = None

    await session.flush()

    return message


async def fail_outbox_message(
    session: AsyncSession,
    *,
    message_id: UUID,
    worker_id: str,
    attempt_number: int,
    max_retries: int,
    retryable: bool = True,
) -> Outbox:

    if max_retries < 0:
        raise ValueError("max_retries cannot be negative")

    message = await get_active_outbox_message(
        session,
        message_id=message_id,
        worker_id=worker_id,
        attempt_number=attempt_number,
    )
    if retryable and message.attempts <= max_retries:
        delay = retry_delay_with_jitter(message.attempts)

        db_now = await session.scalar(select(func.clock_timestamp()))

        message.status = OutboxStatus.RETRY_SCHEDULED

        message.available_at = db_now + timedelta(seconds=delay)

    else:
        message.status = OutboxStatus.FAILED

    message.claimed_by = None
    message.lease_expires_at = None

    await session.flush()

    return message


async def mark_outbox_unknown(
    session: AsyncSession,
    *,
    message_id: UUID,
    worker_id: str,
    attempt_number: int,
) -> Outbox:

    message = await get_active_outbox_message(
        session,
        message_id=message_id,
        worker_id=worker_id,
        attempt_number=attempt_number,
    )

    message.status = OutboxStatus.UNKNOWN

    message.claimed_by = None
    message.lease_expires_at = None

    await session.flush()

    return message
```

### [recovery.py](../src/assistant/runtime/recovery.py)

```python
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.runtime.runs import retry_delay_with_jitter
from assistant.storage.enums import (
    EventStatus,
    OutboxStatus,
    RunStatus,
)

from assistant.storage.models import Event, Outbox, Run


async def recover_expired_events(
    session: AsyncSession,
    *,
    max_retries: int,
    batch_size: int = 100,
) -> int:
    """Recover interrupted events whose processing leases have expired."""

    # Step 1: Validate inputs.
    if max_retries < 0:
        raise ValueError("max_retries cannot be negative")

    if batch_size <= 0:
        raise ValueError("batch_size must be positive")

    # Step 2: Get the current database time.
    db_now = await session.scalar(select(func.clock_timestamp()))

    # Step 3: Find abandoned events.
    stmt = (
        select(Event)
        .where(
            Event.status == EventStatus.PROCESSING,
            Event.lease_expires_at.is_not(None),
            Event.lease_expires_at <= db_now,
        )
        .order_by(
            Event.lease_expires_at,
            Event.id,
        )
        .limit(batch_size)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )

    # Step 4: Execute the query.
    result = await session.execute(stmt)
    events = result.scalars().all()

    # Step 5: Initialize recovery counter.
    recovered_count = 0

    # Step 6: Process each abandoned event.
    for event in events:
        # Find the corresponding execution attempt.
        run_stmt = (
            select(Run)
            .where(
                Run.event_id == event.id,
                Run.attempt_number == event.attempts,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )

        run = await session.scalar(run_stmt)

        # Step 7: Validate the execution record.
        if run is None or run.status != RunStatus.RUNNING:
            raise RuntimeError(f"Inconsistent run state for event {event.id}")

        # Step 8: Mark the interrupted attempt as failed.
        run.status = RunStatus.FAILED
        run.error_message = "Worker lease expired"
        run.finished_at = db_now
        run.result = None

        # Step 9: Check whether another attempt is allowed.
        if event.attempts <= max_retries:
            delay = retry_delay_with_jitter(event.attempts)

            event.status = EventStatus.RETRY_SCHEDULED

            event.available_at = db_now + timedelta(seconds=delay)

        else:
            event.status = EventStatus.FAILED

        # Step 10: Remove the previous worker's ownership.
        event.claimed_by = None
        event.lease_expires_at = None

        # Step 11: Increment recovery counter.
        recovered_count += 1

    # Step 12: Send changes to PostgreSQL.
    await session.flush()

    return recovered_count


async def recover_expired_outbox_messages(
    session: AsyncSession,
    *,
    batch_size: int = 100,
) -> int:

    if batch_size <= 0:
        raise ValueError("batch_size must be positive")

    db_now = await session.scalar(select(func.clock_timestamp()))
    stmt = (
        select(Outbox)
        .where(
            Outbox.status == OutboxStatus.SENDING,
            Outbox.lease_expires_at.is_not(None),
            Outbox.lease_expires_at <= db_now,
        )
        .order_by(
            Outbox.lease_expires_at,
            Outbox.id,
        )
        .limit(batch_size)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )

    result = await session.scalars(stmt)

    messages = result.all()
    for message in messages:
        message.status = OutboxStatus.UNKNOWN

        message.claimed_by = None
        message.lease_expires_at = None

    await session.flush()

    return len(messages)
```

The handlers package also contains an empty `__init__.py`.

## Verification

With Docker running, use the project root and your existing Mac environment.

```bash
UV_PROJECT_ENVIRONMENT="$HOME/venvs/always-on-agent" uv run --locked pytest -q
```

The tests use disposable PostgreSQL. The worker tests exercise custom handler registration, cancellation, renewal during slow work, transient failures, and independent recovery in both directions. The full suite passed 190 tests at this step.
