from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from assistant.runtime.outbox import (
    claim_next_outbox_message,
    fail_outbox_message,
    mark_outbox_unknown,
)
from assistant.runtime.recovery import recover_expired_outbox_messages
from assistant.storage.enums import OutboxStatus, RunStatus
from assistant.storage.models import Channel, Event, Outbox, Run


async def claim(session):
    return await claim_next_outbox_message(session, worker_id="a", lease_seconds=60)


def identity(message):
    return dict(message_id=message.id, worker_id="a", attempt_number=message.attempts)


@pytest.mark.parametrize(
    "attempt,limit,retryable,delay",
    [
        (1, 3, True, 5),
        (3, 3, True, 20),
        (4, 3, True, None),
        (1, 0, True, None),
        (1, 3, False, None),
    ],
)
async def test_failure_policy(db_session, sample_outbox, attempt, limit, retryable, delay):
    sample_outbox.attempts = attempt - 1
    await db_session.flush()
    msg = await claim(db_session)
    start = await db_session.scalar(select(func.clock_timestamp()))
    await fail_outbox_message(db_session, **identity(msg), max_retries=limit, retryable=retryable)
    end = await db_session.scalar(select(func.clock_timestamp()))
    await db_session.refresh(msg)
    assert msg.attempts == attempt
    assert msg.claimed_by is msg.lease_expires_at is msg.sent_at is None
    if delay is None:
        assert msg.status is OutboxStatus.FAILED
    else:
        assert msg.status is OutboxStatus.RETRY_SCHEDULED
        assert (
            start + timedelta(seconds=delay * 0.8)
            <= msg.available_at
            <= end + timedelta(seconds=delay)
        )
    assert await claim(db_session) is None


async def test_uncertain_delivery(db_session, sample_outbox):
    msg = await claim(db_session)
    await mark_outbox_unknown(db_session, **identity(msg))
    await db_session.refresh(msg)
    assert msg.status is OutboxStatus.UNKNOWN
    assert msg.claimed_by is msg.lease_expires_at is msg.sent_at is None
    assert await claim(db_session) is None


async def test_reject_invalid_limits(db_session, sample_outbox):
    msg = await claim(db_session)
    with pytest.raises(ValueError):
        await fail_outbox_message(db_session, **identity(msg), max_retries=-1)
    with pytest.raises(ValueError):
        await recover_expired_outbox_messages(db_session, batch_size=0)
    assert msg.status is OutboxStatus.SENDING


async def test_live_lease_is_untouched(db_session, sample_outbox):
    msg = await claim(db_session)
    assert await recover_expired_outbox_messages(db_session) == 0
    await db_session.refresh(msg)
    assert msg.status is OutboxStatus.SENDING and msg.claimed_by == "a"


async def test_concurrent_recovery_and_rollback(committed_owner):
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
        now = await seed.scalar(select(func.now()))
        for age in (20, 10):
            seed.add(
                Outbox(
                    run=run,
                    channel=channel,
                    payload={},
                    deduplication_key=str(uuid4()),
                    claimed_by="lost",
                    status=OutboxStatus.SENDING,
                    attempts=1,
                    lease_expires_at=now - timedelta(seconds=age),
                )
            )

    async with sessions() as first:
        assert await recover_expired_outbox_messages(first, batch_size=1) == 1
        async with sessions.begin() as second:
            await second.execute(text("SET LOCAL lock_timeout = '1s'"))
            assert await recover_expired_outbox_messages(second) == 1
        await first.rollback()

    async with sessions.begin() as check:
        remaining = (
            await check.scalars(select(Outbox).where(Outbox.status == OutboxStatus.SENDING))
        ).one()
        assert remaining.lease_expires_at == now - timedelta(seconds=20)
        assert await recover_expired_outbox_messages(check) == 1
        assert await recover_expired_outbox_messages(check) == 0
        for row in await check.scalars(select(Outbox)):
            assert row.status is OutboxStatus.UNKNOWN
            assert row.claimed_by is row.lease_expires_at is row.sent_at is None
        assert await claim(check) is None
