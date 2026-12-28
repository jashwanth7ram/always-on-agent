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
