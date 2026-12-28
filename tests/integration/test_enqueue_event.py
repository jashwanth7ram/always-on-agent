import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from assistant.runtime.events import enqueue_event
from assistant.storage.enums import EventStatus
from assistant.storage.models import Event
from tests.integration.checks import rejected


def message(owner_id, channel_id=None):
    return dict(
        owner_id=owner_id,
        channel_id=channel_id,
        event_type="user_message",
        source="cli",
        payload={"text": "original"},
        deduplication_key=f"cli:{uuid4()}",
    )


async def test_new_event(db_session, sample_channel):
    data = message(sample_channel.owner_id, sample_channel.id)
    event, created = await enqueue_event(db_session, **data)
    assert created is True
    await db_session.refresh(event)
    assert all(getattr(event, key) == value for key, value in data.items())
    assert event.status is EventStatus.PENDING
    assert event.attempts == 0


async def test_duplicate_preserves_payload_and_progress(db_session, sample_owner):
    data = message(sample_owner.id)
    first, _ = await enqueue_event(db_session, **data)
    first.status = EventStatus.COMPLETED
    first.attempts = 1
    await db_session.flush()
    db_session.expunge_all()
    data["payload"] = {"text": "replacement"}
    duplicate, created = await enqueue_event(db_session, **data)
    assert created is False
    assert duplicate.id == first.id
    assert duplicate.payload == {"text": "original"}
    assert duplicate.status is EventStatus.COMPLETED
    assert duplicate.attempts == 1


async def test_distinct_keys_same_payload(db_session, sample_owner):
    first, _ = await enqueue_event(db_session, **message(sample_owner.id))
    second, created = await enqueue_event(db_session, **message(sample_owner.id))
    assert created is True
    assert second.id != first.id


async def test_timer_without_channel(db_session, sample_owner):
    data = message(sample_owner.id)
    data.update(source="scheduler", event_type="timer_fired")
    event, created = await enqueue_event(db_session, **data)
    assert created is True
    assert event.channel_id is None


async def test_database_error_propagates(db_session):
    async with rejected(db_session, "23503"):
        await enqueue_event(db_session, **message(uuid4()))


@pytest.mark.parametrize("commit_first", [True, False], ids=["commit", "rollback"])
async def test_concurrent_duplicate(committed_owner, commit_first):
    sessions, owner_id = committed_owner
    data = message(owner_id)
    retry = {**data, "payload": {"text": "retry"}}

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        async with sessions() as writer, sessions.begin() as contender:
            first, created = await enqueue_event(writer, **data)
            assert created is True
            first_id = first.id
            pid = await contender.scalar(text("SELECT pg_backend_pid()"))
            request = tasks.create_task(enqueue_event(contender, **retry))

            # Prove the second INSERT is waiting for the first transaction.
            blocked = text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))")
            while not await writer.scalar(blocked, {"pid": pid}):
                assert not request.done(), "Duplicate returned before the first transaction ended"
                await asyncio.sleep(0.01)

            if commit_first:
                await writer.commit()
            else:
                await writer.rollback()
            second, inserted = await request

    assert inserted is (not commit_first)
    assert (second.id == first_id) is commit_first
    async with sessions() as check:
        rows = await check.scalars(select(Event).where(Event.owner_id == owner_id))
        saved = rows.one()
        assert saved.id == second.id
        assert saved.payload == second.payload == (data if commit_first else retry)["payload"]
