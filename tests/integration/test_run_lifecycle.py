import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from assistant.runtime.events import claim_next_event, enqueue_event
from assistant.runtime.runs import complete_run, create_run
from assistant.storage.enums import EventStatus, RunStatus
from assistant.storage.models import Event, Run


async def start(session):
    event = await claim_next_event(session, worker_id="A", lease_seconds=60)
    run = await create_run(session, event=event, run_type="echo")
    return event, run


@pytest.fixture
async def queued(committed_owner):
    sessions, owner_id = committed_owner
    async with sessions.begin() as seed:
        event, _ = await enqueue_event(
            seed,
            owner_id=owner_id,
            channel_id=None,
            event_type="timer_fired",
            source="scheduler",
            payload={},
            deduplication_key=str(owner_id),
        )
    return sessions, event.id


async def test_claim_and_create_invisible_before_commit(queued):
    sessions, event_id = queued
    async with sessions.begin() as worker:
        event, run = await start(worker)
        assert event.id == event_id
        async with sessions() as reader:
            assert await reader.get(Run, run.id) is None
            assert (await reader.get(Event, event_id)).status is EventStatus.PENDING


async def test_completion_flushed_together(db_session, sample_event):
    event, run = await start(db_session)
    run.error_message = "old error"
    await db_session.flush()
    payload = {"text": "hello", "details": {"count": 1}}
    returned = await complete_run(
        db_session, event_id=event.id, run_id=run.id, worker_id="A", result=payload
    )
    assert returned.id == run.id
    # Bypass ORM autoflush and the identity map.
    connection = await db_session.connection()
    row = (
        await connection.execute(
            select(
                Event.status,
                Event.claimed_by,
                Event.lease_expires_at,
                Event.attempts,
                Run.status,
                Run.result,
                Run.error_message,
                Run.started_at,
                Run.finished_at,
            )
            .join(Run, Run.event_id == Event.id)
            .where(Run.id == run.id)
        )
    ).one()
    assert row[:4] == (EventStatus.COMPLETED, None, None, 1)
    assert row[4:7] == (RunStatus.COMPLETED, payload, None)
    assert row.started_at <= row.finished_at


@pytest.mark.parametrize(
    "case",
    [
        "missing-event",
        "missing-run",
        "wrong-worker",
        "wrong-event",
        "previous-attempt",
        "no-lease",
        "expired",
        "inactive-event",
        "inactive-run",
    ],
)
async def test_rejected_completion_preserves_state(db_session, sample_event, case):
    event, run = await start(db_session)
    args = dict(event_id=event.id, run_id=run.id, worker_id="A")
    if case == "missing-event":
        args["event_id"] = uuid4()
    elif case == "missing-run":
        args["run_id"] = uuid4()
    elif case == "wrong-worker":
        args["worker_id"] = "B"
    elif case == "wrong-event":
        other, _ = await enqueue_event(
            db_session,
            owner_id=event.owner_id,
            channel_id=None,
            event_type="timer_fired",
            source="scheduler",
            payload={},
            deduplication_key=str(uuid4()),
        )
        _, other_run = await start(db_session)
        assert other_run.event_id == other.id
        args["run_id"] = other_run.id
    elif case == "previous-attempt":
        event.attempts += 1
    elif case == "no-lease":
        event.lease_expires_at = None
    elif case == "expired":
        now = await db_session.scalar(select(func.clock_timestamp()))
        event.lease_expires_at = now - timedelta(seconds=1)
    elif case == "inactive-event":
        event.status = EventStatus.CANCELLED
    elif case == "inactive-run":
        run.status = RunStatus.FAILED
    await db_session.flush()
    events = select(Event.__table__).order_by(Event.id)
    runs = select(Run.__table__).order_by(Run.id)
    before = [(await db_session.execute(query)).all() for query in (events, runs)]
    with pytest.raises(ValueError):
        await complete_run(db_session, **args, result={"text": "rejected"})
    await db_session.flush()
    assert [(await db_session.execute(query)).all() for query in (events, runs)] == before


async def test_completion_rollback(queued):
    sessions, event_id = queued
    async with sessions.begin() as worker:
        event, run = await start(worker)
    async with sessions() as writer:
        await complete_run(
            writer, event_id=event_id, run_id=run.id, worker_id="A", result={"text": "discard"}
        )
        await writer.rollback()
    async with sessions() as reader:
        saved = await reader.get(Event, event_id)
        attempt = await reader.get(Run, run.id)
        assert saved.status is EventStatus.PROCESSING
        assert saved.claimed_by == "A"
        assert saved.lease_expires_at == event.lease_expires_at
        assert attempt.status is RunStatus.RUNNING
        assert attempt.result is attempt.finished_at is None


async def test_concurrent_completion_cannot_overwrite_result(queued):
    sessions, event_id = queued
    async with sessions.begin() as worker:
        _, run = await start(worker)
    args = dict(event_id=event_id, run_id=run.id, worker_id="A")
    async with asyncio.timeout(10), sessions() as second, sessions() as first:
        # Keep both objects in the second session's identity map across the race.
        cached_event = await second.get(Event, event_id)
        cached_run = await second.get(Run, run.id)
        assert cached_event.status is EventStatus.PROCESSING
        assert cached_run.status is RunStatus.RUNNING
        pid = await second.scalar(text("SELECT pg_backend_pid()"))
        await complete_run(first, **args, result={"text": "winner"})
        pending = asyncio.create_task(complete_run(second, **args, result={"text": "late"}))
        try:
            blocked = text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))")
            while not await first.scalar(blocked, {"pid": pid}):
                assert not pending.done(), "Second completion bypassed the row lock"
                await asyncio.sleep(0.01)
            await first.commit()
            with pytest.raises(ValueError):
                await pending
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
    async with sessions() as reader:
        assert (await reader.get(Event, event_id)).status is EventStatus.COMPLETED
        assert (await reader.get(Run, run.id)).result == {"text": "winner"}
