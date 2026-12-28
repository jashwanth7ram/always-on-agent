from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select, text

from assistant.runtime.events import claim_next_event
from assistant.storage.enums import EventStatus
from assistant.storage.models import Event


def pending(owner_id, number):
    return Event(
        id=UUID(int=number),
        owner_id=owner_id,
        event_type="timer_fired",
        source="scheduler",
        payload={},
        deduplication_key=f"timer:{number}",
    )


async def claim(session, worker="A", seconds=30):
    return await claim_next_event(session, worker_id=worker, lease_seconds=seconds)


async def test_returns_claimed_event(db_session, sample_event):
    assert await claim(db_session) is sample_event


async def test_flush_before_return(db_session, sample_event):
    await claim(db_session)
    # Read through the connection so ORM autoflush cannot conceal a missing flush.
    connection = await db_session.connection()
    status = await connection.scalar(select(Event.status).where(Event.id == sample_event.id))
    assert status == EventStatus.PROCESSING


@pytest.mark.parametrize("attempts", [0, 2])
async def test_lease_and_attempt(db_session, sample_event, attempts):
    now = await db_session.scalar(select(func.now()))
    if attempts:
        sample_event.status = EventStatus.RETRY_SCHEDULED
        sample_event.attempts = attempts
        await db_session.flush()
    await claim(db_session, seconds=17)
    assert sample_event.status is EventStatus.PROCESSING
    assert sample_event.claimed_by == "A"
    assert sample_event.attempts == attempts + 1
    assert sample_event.lease_expires_at == now + timedelta(seconds=17)


@pytest.mark.parametrize("seconds", [-1, 0])
async def test_invalid_duration(db_session, sample_event, seconds):
    with pytest.raises(ValueError):
        await claim(db_session, seconds=seconds)
    assert sample_event.status is EventStatus.PENDING


async def test_empty_queue(db_session):
    assert await claim(db_session) is None


@pytest.mark.parametrize("status", [EventStatus.PENDING, EventStatus.RETRY_SCHEDULED])
async def test_not_due(db_session, sample_event, status):
    sample_event.status = status
    sample_event.available_at += timedelta(hours=1)
    await db_session.flush()
    assert await claim(db_session) is None
    assert sample_event.status is status
    assert sample_event.attempts == 0


@pytest.mark.parametrize(
    "status", [EventStatus.CANCELLED, EventStatus.FAILED, EventStatus.COMPLETED]
)
async def test_terminal_event(db_session, sample_event, status):
    sample_event.status = status
    await db_session.flush()
    assert await claim(db_session) is None
    assert sample_event.status is status


@pytest.mark.parametrize("offset", [-1, 0, 1], ids=["expired", "expires-now", "active"])
async def test_processing_requires_separate_recovery(db_session, sample_event, offset):
    now = await db_session.scalar(select(func.now()))
    sample_event.status = EventStatus.PROCESSING
    sample_event.claimed_by = "original"
    sample_event.attempts = 1
    sample_event.lease_expires_at = now + timedelta(seconds=offset)
    await db_session.flush()
    assert await claim(db_session) is None
    assert sample_event.claimed_by == "original"
    assert sample_event.attempts == 1
    assert sample_event.lease_expires_at == now + timedelta(seconds=offset)


async def test_order_and_limit(db_session, sample_owner):
    now = await db_session.scalar(select(func.now()))
    events = [pending(sample_owner.id, i) for i in (4, 3, 2, 1)]
    for event, age, delay in zip(events, [4, 4, 5, 6], [2, 2, 2, 1], strict=True):
        event.created_at = now - timedelta(minutes=age)
        event.available_at = now - timedelta(minutes=delay)
    db_session.add_all(events)
    await db_session.flush()
    for worker, expected in enumerate([2, 3, 4, 1], 1):
        await claim(db_session, str(worker))
        claimed = [e.id.int for e in events if e.claimed_by == str(worker)]
        assert claimed == [expected]


@pytest.mark.parametrize("count", [1, 2])
async def test_concurrent_workers_skip_locked(committed_owner, count):
    sessions, owner_id = committed_owner
    async with sessions.begin() as seed:
        seed.add_all(pending(owner_id, i) for i in range(1, count + 1))

    # Hold A's transaction open throughout B's claim on another connection.
    async with sessions.begin() as first:
        await claim(first, "A")
        async with sessions.begin() as second:
            await second.execute(text("SET LOCAL lock_timeout = '1s'"))
            result = await claim(second, "B")
            if count == 1:
                assert result is None

    async with sessions() as check:
        rows = list(await check.scalars(select(Event).order_by(Event.id)))
        assert [e.claimed_by for e in rows] == ["A", "B"][:count]
        assert all(e.attempts == 1 and e.status is EventStatus.PROCESSING for e in rows)


async def test_rollback_releases_claim(committed_owner):
    sessions, owner_id = committed_owner
    async with sessions.begin() as seed:
        seed.add(pending(owner_id, 1))
    async with sessions() as first:
        await claim(first)
        await first.rollback()
    async with sessions.begin() as second:
        await claim(second, "B")
    async with sessions() as check:
        event = await check.get(Event, UUID(int=1))
        assert event.claimed_by == "B"
        assert event.attempts == 1
