from uuid import uuid4

import pytest
from sqlalchemy import text

from assistant.storage.enums import EventStatus
from assistant.storage.models import Event
from tests.integration.checks import rejected


async def test_create_event(sample_event, sample_channel, sample_owner):
    assert sample_event.owner_id == sample_owner.id
    assert sample_event.channel_id == sample_channel.id
    assert sample_event.available_at.tzinfo
    assert sample_event.claimed_by is sample_event.lease_expires_at is None


async def test_default_status(sample_event):
    assert sample_event.status is EventStatus.PENDING


async def test_default_attempts(sample_event):
    assert sample_event.attempts == 0


async def test_duplicate_event(db_session, sample_event):
    async with rejected(db_session, "23505"):
        db_session.add(
            Event(
                owner_id=sample_event.owner_id,
                event_type="user_message",
                source="cli",
                payload={},
                deduplication_key=sample_event.deduplication_key,
            )
        )


async def test_negative_attempts(db_session, sample_event):
    async with rejected(db_session, "23514", "ck_events_attempts_non_negative"):
        sample_event.attempts = -1


async def test_invalid_status(db_session, sample_event):
    async with rejected(db_session, "23514", "ck_events_status"):
        await db_session.execute(
            text("UPDATE events SET status='invalid' WHERE id=:id"), {"id": sample_event.id}
        )


async def test_timer_has_no_channel(db_session, sample_owner):
    timer = Event(
        owner=sample_owner,
        event_type="timer_fired",
        source="scheduler",
        payload={},
        deduplication_key="timer:1",
    )
    db_session.add(timer)
    await db_session.flush()
    assert timer.channel_id is None


async def test_payload_roundtrip(db_session, sample_event):
    await db_session.refresh(sample_event)
    assert sample_event.payload == {"text": "hello", "files": [{"id": 1}]}


@pytest.mark.parametrize("column", ["owner_id", "channel_id"])
async def test_unknown_reference(db_session, sample_event, column):
    async with rejected(db_session, "23503"):
        setattr(sample_event, column, uuid4())
