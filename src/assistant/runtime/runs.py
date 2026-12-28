import random
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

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
