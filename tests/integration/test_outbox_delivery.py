from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from assistant.runtime.outbox import claim_next_outbox_message, mark_outbox_sent
from assistant.storage.enums import OutboxStatus, RunStatus
from assistant.storage.models import Channel, Event, Outbox, Run


async def claim(session, worker="a", seconds=60):
    return await claim_next_outbox_message(session, worker_id=worker, lease_seconds=seconds)


async def confirm(session, message, worker="a", attempt=1):
    return await mark_outbox_sent(
        session, message_id=message.id, worker_id=worker, attempt_number=attempt
    )


async def test_claim_and_confirm(db_session, sample_outbox):
    start = await db_session.scalar(select(func.clock_timestamp()))
    message = await claim(db_session)
    end = await db_session.scalar(select(func.clock_timestamp()))
    assert message.id == sample_outbox.id
    assert message.status is OutboxStatus.SENDING
    assert message.claimed_by == "a" and message.attempts == 1
    assert start <= message.lease_expires_at - timedelta(seconds=60) <= end
    sent = await confirm(db_session, message)
    await db_session.refresh(sent)
    assert sent.status is OutboxStatus.SENT and sent.sent_at >= end
    assert sent.lease_expires_at is sent.claimed_by is None
    with pytest.raises(ValueError):
        await confirm(db_session, message)


@pytest.mark.parametrize("seconds", [0, -1])
async def test_invalid_lease(db_session, sample_outbox, seconds):
    with pytest.raises(ValueError):
        await claim(db_session, seconds=seconds)
    assert sample_outbox.attempts == 0


@pytest.mark.parametrize("worker,attempt", [("b", 1), ("a", 0), ("a", 2)])
async def test_reject_wrong_owner_or_attempt(db_session, sample_outbox, worker, attempt):
    message = await claim(db_session)
    with pytest.raises(ValueError):
        await confirm(db_session, message, worker, attempt)
    assert message.sent_at is None


@pytest.mark.parametrize("missing", [True, False])
async def test_reject_invalid_lease(db_session, sample_outbox, missing):
    message = await claim(db_session)
    message.lease_expires_at = None if missing else message.created_at
    await db_session.flush()
    with pytest.raises(ValueError, match="expired"):
        await confirm(db_session, message)
    assert message.status is OutboxStatus.SENDING


@pytest.mark.parametrize(
    "status", [OutboxStatus.UNKNOWN, OutboxStatus.FAILED, OutboxStatus.SENDING, OutboxStatus.SENT]
)
async def test_skip_ineligible(db_session, sample_outbox, status):
    sample_outbox.status = status
    if status is OutboxStatus.SENT:
        sample_outbox.sent_at = sample_outbox.created_at
    await db_session.flush()
    assert await claim(db_session) is None


async def test_retry_only_when_due(db_session, sample_outbox):
    sample_outbox.status = OutboxStatus.RETRY_SCHEDULED
    sample_outbox.attempts = 1
    sample_outbox.available_at += timedelta(hours=1)
    await db_session.flush()
    assert await claim(db_session) is None
    sample_outbox.available_at = sample_outbox.created_at
    await db_session.flush()
    assert (await claim(db_session)).attempts == 2


@pytest.mark.parametrize("count", [1, 2])
async def test_skip_locked_and_rollback(committed_owner, count):
    sessions, owner_id = committed_owner
    async with sessions.begin() as seed:
        channel = Channel(owner_id=owner_id, channel_type="cli", external_id=str(owner_id))
        event = Event(
            owner_id=owner_id,
            channel=channel,
            event_type="user_message",
            source="cli",
            payload={},
            deduplication_key=str(uuid4()),
        )
        run = Run(event=event, run_type="echo", attempt_number=1, status=RunStatus.COMPLETED)
        for _ in range(count):
            seed.add(Outbox(run=run, channel=channel, payload={}, deduplication_key=str(uuid4())))

    async with sessions() as first:
        message = await claim(first)
        first_id = message.id
        async with sessions.begin() as other:
            await other.execute(text("SET LOCAL lock_timeout = '1s'"))
            second = await claim(other, "b")
            if count == 1:
                assert second is None
            else:
                assert second.id != first_id
        await confirm(first, message)
        await first.rollback()

    async with sessions() as check:
        restored = await check.get(Outbox, first_id)
        assert restored.status is OutboxStatus.PENDING
        assert restored.attempts == 0 and restored.sent_at is None
        assert (await claim(check, "c")).id == first_id
