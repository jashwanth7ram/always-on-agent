from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from assistant.storage.models import Channel, Owner
from tests.integration.checks import rejected


async def test_create_owner(db_session, sample_owner):
    await db_session.commit()
    await db_session.refresh(sample_owner)
    assert sample_owner.name == "Test owner"


async def test_owner_defaults(sample_owner):
    assert sample_owner.timezone == "Asia/Kolkata"
    assert sample_owner.is_active
    assert sample_owner.created_at.tzinfo and sample_owner.updated_at.tzinfo


async def test_distinct_ids(db_session, sample_owner):
    other = Owner(name="Another")
    db_session.add(other)
    await db_session.flush()
    assert other.id.version == sample_owner.id.version == 4
    assert other.id != sample_owner.id


async def test_create_channel(sample_channel, sample_owner):
    assert sample_channel.owner_id == sample_owner.id
    assert sample_channel.is_active


async def test_owner_channels(db_session, sample_channel):
    db_session.expunge_all()
    owner = await db_session.scalar(
        select(Owner).options(selectinload(Owner.channels).selectinload(Channel.owner))
    )
    assert [c.id for c in owner.channels] == [sample_channel.id]
    assert owner.channels[0].owner is owner


async def test_duplicate_channel(db_session, sample_channel):
    async with rejected(db_session, "23505", "uq_channels_type_external_id"):
        db_session.add(
            Channel(owner_id=sample_channel.owner_id, channel_type="cli", external_id="local")
        )


async def test_invalid_owner(db_session):
    async with rejected(db_session, "23503"):
        db_session.add(Channel(owner_id=uuid4(), channel_type="cli", external_id="local"))


async def test_delete_owner_with_channel(db_session, sample_owner, sample_channel):
    await db_session.refresh(sample_owner, ["channels"])
    async with rejected(db_session, "23503"):
        await db_session.delete(sample_owner)
