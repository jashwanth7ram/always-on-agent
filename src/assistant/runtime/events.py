from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.storage.enums import EventStatus
from assistant.storage.models import Event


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
    lookup = select(Event).where(Event.deduplication_key == deduplication_key)
    result = await session.execute(lookup)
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
    # Only the oldest unfinished chat may run, even with several workers.
    first_chat = (
        select(Event.id)
        .where(
            Event.event_type == "chat_message",
            Event.status.in_(
                [EventStatus.PENDING, EventStatus.RETRY_SCHEDULED, EventStatus.PROCESSING]
            ),
        )
        .order_by((Event.status == EventStatus.PROCESSING).desc(), Event.created_at, Event.id)
        .limit(1)
        .correlate(None)
        .scalar_subquery()
    )
    # Keep a worker available for the owner when many jobs are queued.
    specialists = ("specialist", "followup")
    first_job = (
        select(Event.id)
        .where(
            Event.event_type.in_(specialists),
            Event.status.in_(
                [EventStatus.PENDING, EventStatus.RETRY_SCHEDULED, EventStatus.PROCESSING]
            ),
        )
        .order_by((Event.status == EventStatus.PROCESSING).desc(), Event.available_at, Event.id)
        .limit(1)
        .correlate(None)
        .scalar_subquery()
    )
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
            Event.event_type != "background_notice",
            (Event.event_type.not_in(specialists)) | (Event.id == first_job),
            (Event.event_type != "chat_message") | (Event.id == first_chat),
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
