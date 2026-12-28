from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from assistant.runtime.events import claim_next_event
from assistant.runtime.recovery import recover_expired_events
from assistant.runtime.runs import complete_run, create_run
from assistant.storage.enums import EventStatus, RunStatus
from assistant.storage.models import Event, Run


async def interrupted(session, owner_id, *, attempt=1, age=60):
    """Seed a committed-looking claim without waiting for a real lease timeout."""
    now = await session.scalar(select(func.now()))
    event = Event(
        owner_id=owner_id,
        event_type="timer_fired",
        source="scheduler",
        payload={},
        deduplication_key=str(uuid4()),
        attempts=attempt,
        status=EventStatus.PROCESSING,
        claimed_by="original",
        lease_expires_at=now - timedelta(seconds=age) if age is not None else None,
    )
    session.add(event)
    await session.flush()
    run = await create_run(session, event=event, run_type="echo")
    return event, run


@pytest.mark.parametrize("limit, size", [(-1, 1), (3, 0), (3, -1)])
async def test_invalid_settings(db_session, limit, size):
    with pytest.raises(ValueError):
        await recover_expired_events(db_session, max_retries=limit, batch_size=size)


async def test_empty(db_session):
    assert await recover_expired_events(db_session, max_retries=3) == 0


@pytest.mark.parametrize("age", [-60, None], ids=["active", "no-deadline"])
async def test_no_expired_lease(db_session, sample_owner, age):
    event, run = await interrupted(db_session, sample_owner.id, age=age)
    assert await recover_expired_events(db_session, max_retries=3) == 0
    assert event.claimed_by == "original"
    assert run.status is RunStatus.RUNNING


@pytest.mark.parametrize("status", [s for s in EventStatus if s != EventStatus.PROCESSING])
async def test_other_status_ignored(db_session, sample_event, status):
    sample_event.status = status
    sample_event.lease_expires_at = sample_event.available_at - timedelta(seconds=10)
    await db_session.flush()
    assert await recover_expired_events(db_session, max_retries=3) == 0
    assert sample_event.status is status


@pytest.mark.parametrize(
    "attempt, limit, delay",
    [
        (1, 3, 5),
        (3, 3, 20),
        (4, 3, None),
        (1, 0, None),
        (7, 7, 300),
    ],
)
async def test_retry_boundaries(db_session, sample_owner, attempt, limit, delay):
    event, run = await interrupted(db_session, sample_owner.id, attempt=attempt)
    assert await recover_expired_events(db_session, max_retries=limit) == 1
    # Read without ORM autoflush so a missing flush is observable.
    connection = await db_session.connection()
    row = (
        await connection.execute(
            select(
                Event.status,
                Event.attempts,
                Event.claimed_by,
                Event.lease_expires_at,
                Event.available_at,
                Run.status,
                Run.finished_at,
                Run.error_message,
                Run.result,
            )
            .join(Run, Run.event_id == Event.id)
            .where(Run.id == run.id)
        )
    ).one()
    expected = EventStatus.FAILED if delay is None else EventStatus.RETRY_SCHEDULED
    assert row[:4] == (expected, attempt, None, None)
    assert row[5] is RunStatus.FAILED
    assert row.finished_at >= run.started_at
    assert row.error_message == "Worker lease expired"
    assert row.result is None
    if delay is not None:
        assert delay * 0.8 <= (row.available_at - row.finished_at).total_seconds() <= delay
    assert await recover_expired_events(db_session, max_retries=limit) == 0
    assert await claim_next_event(db_session, worker_id="B", lease_seconds=60) is None


async def test_reclaim_preserves_history_and_rejects_old_worker(db_session, sample_owner):
    event, old = await interrupted(db_session, sample_owner.id)
    await recover_expired_events(db_session, max_retries=3)
    event.available_at = await db_session.scalar(select(func.now()))
    await db_session.flush()
    claimed = await claim_next_event(db_session, worker_id="B", lease_seconds=60)
    new = await create_run(db_session, event=claimed, run_type="echo")
    with pytest.raises(ValueError):
        await complete_run(
            db_session,
            event_id=event.id,
            run_id=old.id,
            worker_id="original",
            result={"text": "late"},
        )
    assert new.attempt_number == 2
    assert await recover_expired_events(db_session, max_retries=3) == 0
    history = await db_session.execute(
        select(Run.attempt_number, Run.status)
        .where(Run.event_id == event.id)
        .order_by(Run.attempt_number)
    )
    assert history.all() == [(1, RunStatus.FAILED), (2, RunStatus.RUNNING)]


@pytest.mark.parametrize("count", [1, 2])
async def test_concurrent_recovery_skips_locked_rows(committed_owner, count):
    sessions, owner_id = committed_owner
    async with sessions.begin() as seed:
        recent = None
        if count == 2:
            recent, _ = await interrupted(seed, owner_id, age=10)
        oldest, _ = await interrupted(seed, owner_id, age=120)

    # A holds the oldest row uncommitted while B recovers everything else.
    async with sessions() as first:
        assert await recover_expired_events(first, max_retries=3, batch_size=1) == 1
        assert (await first.get(Event, oldest.id)).status is EventStatus.RETRY_SCHEDULED
        async with sessions.begin() as second:
            await second.execute(text("SET LOCAL lock_timeout = '1s'"))
            assert await recover_expired_events(second, max_retries=3) == count - 1
            assert (await second.get(Event, oldest.id)).status is EventStatus.PROCESSING
            if recent:
                assert (await second.get(Event, recent.id)).status is EventStatus.RETRY_SCHEDULED
        await first.rollback()

    async with sessions.begin() as third:
        assert await recover_expired_events(third, max_retries=3) == 1
    async with sessions() as check:
        assert await recover_expired_events(check, max_retries=3) == 0
        rows = await check.execute(
            select(Event.status, Run.status)
            .join(Run, Run.event_id == Event.id)
            .where(Event.owner_id == owner_id)
        )
        assert rows.all() == [(EventStatus.RETRY_SCHEDULED, RunStatus.FAILED)] * count


@pytest.mark.parametrize("missing", [True, False], ids=["missing-run", "closed-run"])
async def test_inconsistent_run_rolls_back_batch(committed_owner, missing):
    sessions, owner_id = committed_owner
    async with sessions.begin() as seed:
        good, active = await interrupted(seed, owner_id, age=120)
        broken, run = await interrupted(seed, owner_id, age=30)
        if missing:
            await seed.delete(run)
        else:
            run.status = RunStatus.CANCELLED
    with pytest.raises(RuntimeError, match=str(broken.id)):
        async with sessions.begin() as worker:
            await recover_expired_events(worker, max_retries=3)
    async with sessions() as check:
        assert (await check.get(Event, good.id)).status is EventStatus.PROCESSING
        assert (await check.get(Run, active.id)).status is RunStatus.RUNNING
