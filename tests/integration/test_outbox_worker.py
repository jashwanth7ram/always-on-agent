import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select

from assistant.storage.enums import OutboxStatus, RunStatus
from assistant.storage.models import Channel, Event, Outbox, Run


@pytest.fixture
def ow(monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only")
    from assistant.runtime import outbox_worker

    return outbox_worker


@pytest.fixture
async def queued(committed_owner, monkeypatch, ow):
    sessions, owner = committed_owner
    monkeypatch.setattr(ow, "AsyncSessionLocal", sessions)
    async with sessions.begin() as s:
        channel = Channel(owner_id=owner, channel_type="cli", external_id=str(owner))
        event = Event(
            owner_id=owner,
            channel=channel,
            event_type="user_message",
            source="cli",
            payload={},
            deduplication_key=str(uuid4()),
        )
        run = Run(event=event, run_type="echo", attempt_number=1, status=RunStatus.COMPLETED)
        msg = Outbox(
            run=run, channel=channel, payload={"text": "hello"}, deduplication_key=str(uuid4())
        )
        s.add(msg)
    return sessions, msg


async def test_once(queued, capsys, ow):
    sessions, msg = queued
    assert sorted(
        await asyncio.gather(*(ow.process_next_outbox_message(i) for i in ["a", "b"]))
    ) == [False, True]
    assert capsys.readouterr().out == "Assistant: hello\n"
    async with sessions() as s:
        row = await s.get(Outbox, msg.id)
        assert row.status == OutboxStatus.SENT and row.sent_at and row.attempts == 1


@pytest.mark.parametrize(
    "issue", ["inactive", "unsupported", "invalid", "uncertain", "retry", "timeout"]
)
async def test_paths(queued, issue, monkeypatch, capsys, ow):
    sessions, msg = queued
    async with sessions.begin() as s:
        channel = await s.get(Channel, msg.channel_id)
        if issue == "inactive":
            channel.is_active = False
        if issue == "unsupported":
            channel.channel_type = "telegram"
        if issue == "invalid":
            (await s.get(Outbox, msg.id)).payload = {}
    if issue in {"uncertain", "retry", "timeout"}:

        async def sender(*args):
            if issue == "retry":
                raise ow.RetryableDeliveryError()
            if issue == "timeout":
                await asyncio.sleep(10)
            raise OSError()

        monkeypatch.setattr(ow, "deliver", sender)
        monkeypatch.setattr(ow.settings, "worker_lease_seconds", 1)
    await ow.process_next_outbox_message("A")
    async with sessions() as s:
        row = await s.get(Outbox, msg.id)
        assert row.status.value == {
            "uncertain": "unknown",
            "timeout": "unknown",
            "retry": "retry_scheduled",
        }.get(issue, "failed")
        assert row.sent_at is row.claimed_by is None
    assert not await ow.process_next_outbox_message("B")
    assert not capsys.readouterr().out


async def test_pipeline(committed_owner, monkeypatch, capsys, ow):
    from assistant.runtime import worker

    sessions, owner = committed_owner
    for module in [worker, ow]:
        monkeypatch.setattr(module, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(ow.settings, "worker_poll_interval", 0.05)
    async with sessions.begin() as s:
        channel = Channel(owner_id=owner, channel_type="cli", external_id=str(owner))
        event = Event(
            owner_id=owner,
            channel=channel,
            event_type="user_message",
            source="cli",
            payload={"text": "Hello"},
            deduplication_key=str(uuid4()),
        )
        s.add(event)
    task = asyncio.create_task(worker.run_workers())
    try:
        async with asyncio.timeout(5):
            while True:
                async with sessions() as s:
                    if await s.scalar(select(Outbox.id).where(Outbox.status == OutboxStatus.SENT)):
                        break
                await asyncio.sleep(0.05)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert capsys.readouterr().out == "Assistant: Echo: Hello\n"


async def test_confirmed_rejection_then_success(queued, ow, monkeypatch, capsys):
    sessions, message = queued
    deliver = ow.deliver

    async def reject(channel, payload):
        raise ow.RetryableDeliveryError()

    monkeypatch.setattr(ow, "deliver", reject)
    await ow.process_next_outbox_message("first")
    async with sessions.begin() as session:
        row = await session.get(Outbox, message.id)
        assert row.status == OutboxStatus.RETRY_SCHEDULED
        row.available_at = row.created_at
    monkeypatch.setattr(ow, "deliver", deliver)
    assert await ow.process_next_outbox_message("second")
    async with sessions() as session:
        row = await session.get(Outbox, message.id)
        assert row.status == OutboxStatus.SENT and row.attempts == 2
    assert capsys.readouterr().out == "Assistant: hello\n"
