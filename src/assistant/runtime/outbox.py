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
    lookup = select(Outbox).where(Outbox.deduplication_key == deduplication_key)

    result = await session.execute(lookup)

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
