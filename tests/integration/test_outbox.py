from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import selectinload

from assistant.storage.enums import OutboxStatus
from assistant.storage.models import Channel, Outbox, Run
from tests.integration.checks import rejected


async def test_create_message(db_session, sample_outbox, sample_run, sample_channel):
    await db_session.refresh(sample_outbox)
    assert sample_outbox.run_id == sample_run.id
    assert sample_outbox.channel_id == sample_channel.id
    assert sample_outbox.payload == {"text": "echo", "files": []}


async def test_delivery_defaults(sample_outbox):
    assert sample_outbox.status is OutboxStatus.PENDING
    assert sample_outbox.attempts == 0
    assert sample_outbox.available_at.tzinfo
    assert sample_outbox.sent_at is None
    assert sample_outbox.lease_expires_at is None
    assert sample_outbox.claimed_by is None


async def test_duplicate_reply(db_session, sample_outbox):
    async with rejected(db_session, "23505", "uq_outbox_deduplication_key"):
        db_session.add(
            Outbox(
                run_id=sample_outbox.run_id,
                channel_id=sample_outbox.channel_id,
                payload={},
                deduplication_key=sample_outbox.deduplication_key,
            )
        )


async def test_negative_attempts(db_session, sample_outbox):
    async with rejected(db_session, "23514", "ck_outbox_attempts_nonnegative"):
        sample_outbox.attempts = -1


async def test_invalid_status(db_session, sample_outbox):
    async with rejected(db_session, "23514", "ck_outbox_status"):
        await db_session.execute(
            text("UPDATE outbox SET status='invalid' WHERE id=:id"),
            {"id": sample_outbox.id},
        )


@pytest.mark.parametrize("status", list(OutboxStatus))
async def test_delivery_status(db_session, sample_outbox, status):
    sample_outbox.status = status
    sent_at = sample_outbox.created_at if status is OutboxStatus.SENT else None
    sample_outbox.sent_at = sent_at
    await db_session.flush()
    await db_session.refresh(sample_outbox)
    assert sample_outbox.status is status
    assert sample_outbox.sent_at == sent_at


@pytest.mark.parametrize("status", list(OutboxStatus))
async def test_inconsistent_delivery_time(db_session, sample_outbox, status):
    async with rejected(db_session, "23514", "ck_outbox_sent_status"):
        sample_outbox.status = status
        sample_outbox.sent_at = None if status is OutboxStatus.SENT else sample_outbox.created_at


async def test_sent_before_creation(db_session, sample_outbox):
    async with rejected(db_session, "23514", "ck_outbox_sent_after_created"):
        sample_outbox.status = OutboxStatus.SENT
        sample_outbox.sent_at = sample_outbox.created_at - timedelta(seconds=1)


async def test_message_relationships(db_session, sample_outbox):
    db_session.expunge_all()
    row = await db_session.scalar(
        select(Outbox).options(
            selectinload(Outbox.run).selectinload(Run.outbox_messages),
            selectinload(Outbox.channel).selectinload(Channel.outbox_messages),
        )
    )
    assert row.id == sample_outbox.id
    assert row.run.outbox_messages == [row]
    assert row.channel.outbox_messages == [row]


@pytest.mark.parametrize("column", ["run_id", "channel_id"])
async def test_missing_reference(db_session, sample_outbox, column):
    async with rejected(db_session, "23503"):
        setattr(sample_outbox, column, uuid4())
