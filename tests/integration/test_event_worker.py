from uuid import uuid4

import pytest
from sqlalchemy import select

from assistant.storage.enums import EventStatus, OutboxStatus, RunStatus
from assistant.storage.models import Channel, Event, Outbox, Run


@pytest.mark.parametrize(
    "kind,payload,success",
    [
        ("user_message", {"text": "hello"}, True),
        ("user_message", {"text": " "}, False),
        ("unsupported", {}, False),
    ],
)
async def test_process_one_event(committed_owner, monkeypatch, kind, payload, success):
    sessions, owner_id = committed_owner
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only")
    from assistant.runtime import worker

    monkeypatch.setattr(worker, "AsyncSessionLocal", sessions)
    async with sessions.begin() as seed:
        channel = Channel(owner_id=owner_id, channel_type="cli", external_id=str(owner_id))
        event = Event(
            owner_id=owner_id,
            channel=channel,
            event_type=kind,
            source="cli",
            payload=payload,
            deduplication_key=str(uuid4()),
        )
        seed.add(event)

    assert await worker.process_next_event("test-worker") is True
    assert await worker.process_next_event("test-worker") is False
    async with sessions() as check:
        saved = await check.get(Event, event.id)
        run = (await check.scalars(select(Run).where(Run.event_id == event.id))).one()
        replies = list(await check.scalars(select(Outbox).where(Outbox.run_id == run.id)))
        assert saved.claimed_by is saved.lease_expires_at is None
        assert run.finished_at is not None
        if success:
            assert saved.status is EventStatus.COMPLETED
            assert run.status is RunStatus.COMPLETED
            assert len(replies) == 1 and replies[0].status is OutboxStatus.PENDING
            assert replies[0].payload == run.result == {"text": "Echo: hello"}
            assert replies[0].deduplication_key == f"reply:{event.id}"
        else:
            assert saved.status is EventStatus.FAILED
            assert run.status is RunStatus.FAILED
            assert replies == []
