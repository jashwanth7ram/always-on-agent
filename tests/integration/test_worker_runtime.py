import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from assistant.runtime.handlers.registry import HANDLERS, HandlerRegistration
from assistant.storage.enums import EventStatus, OutboxStatus, RunStatus
from assistant.storage.models import Channel, Event, Outbox, Run


@pytest.fixture
async def runtime(committed_owner, monkeypatch):
    sessions, owner_id = committed_owner
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only")
    from assistant.runtime import worker

    monkeypatch.setattr(worker, "AsyncSessionLocal", sessions)
    async with sessions.begin() as seed:
        channel = Channel(owner_id=owner_id, channel_type="cli", external_id=str(owner_id))
        event = Event(
            owner_id=owner_id,
            channel=channel,
            event_type="custom",
            source="cli",
            payload={"text": "test"},
            deduplication_key=str(uuid4()),
        )
        seed.add(event)
    return worker, sessions, event


async def test_slow_handler_keeps_claim(runtime, monkeypatch):
    worker, sessions, event = runtime
    monkeypatch.setattr(worker.settings, "worker_lease_seconds", 1)

    async def slow(payload):
        await asyncio.sleep(1.2)
        async with sessions.begin() as session:
            count = await worker.recover_expired_events(session, max_retries=3)
            assert count == 0
        return {"answer": payload["text"]}

    monkeypatch.setitem(HANDLERS, "custom", HandlerRegistration("specialist", slow))
    assert await worker.process_next_event("first")
    async with sessions() as check:
        run = (await check.scalars(select(Run).where(Run.event_id == event.id))).one()
        assert run.run_type == "specialist" and run.status is RunStatus.COMPLETED
        assert run.result == {"answer": "test"}


async def test_cancel_stops_handler_and_renewal(runtime, monkeypatch):
    worker, sessions, event = runtime
    started, stopped = asyncio.Event(), asyncio.Event()

    async def blocked(payload):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setitem(HANDLERS, "custom", HandlerRegistration("specialist", blocked))
    task = asyncio.create_task(worker.process_next_event("first"))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert stopped.is_set()
    async with sessions() as check:
        assert (await check.get(Event, event.id)).status is EventStatus.PROCESSING


async def test_transient_handler_failure(runtime, monkeypatch):
    worker, sessions, event = runtime

    async def temporary(payload):
        raise TimeoutError("sensitive details")

    monkeypatch.setitem(HANDLERS, "custom", HandlerRegistration("maintenance", temporary))
    assert await worker.process_next_event("first")
    async with sessions() as check:
        assert (await check.get(Event, event.id)).status is EventStatus.RETRY_SCHEDULED
        run = await check.scalar(select(Run).where(Run.event_id == event.id))
        assert run.error_message == "TimeoutError"


@pytest.mark.parametrize("broken", ["events", "outbox"])
async def test_independent_recovery(runtime, monkeypatch, broken):
    worker, sessions, event = runtime
    async with sessions.begin() as seed:
        row = await seed.get(Event, event.id)
        row.status = EventStatus.PROCESSING
        row.claimed_by = "lost"
        row.attempts = 1
        row.lease_expires_at = await seed.scalar(select(func.now())) - timedelta(seconds=1)
        run = Run(event_id=row.id, run_type="echo", attempt_number=1)
        msg = Outbox(
            run=run,
            channel_id=row.channel_id,
            payload={},
            attempts=1,
            deduplication_key=str(uuid4()),
            status=OutboxStatus.SENDING,
            claimed_by="lost",
            lease_expires_at=row.lease_expires_at,
        )
        seed.add(msg)

    async def abort(session, **kwargs):
        await session.execute(text("SELECT 1 / 0"))

    target = "recover_expired_events" if broken == "events" else "recover_expired_outbox_messages"
    monkeypatch.setattr(worker, target, abort)
    await worker.recover_once()
    async with sessions() as check:
        saved_event = await check.get(Event, event.id)
        saved_msg = await check.get(Outbox, msg.id)
        if broken == "events":
            assert saved_msg.status is OutboxStatus.UNKNOWN
            assert saved_event.status is EventStatus.PROCESSING
        else:
            assert saved_event.status is EventStatus.RETRY_SCHEDULED
            assert saved_msg.status is OutboxStatus.SENDING
