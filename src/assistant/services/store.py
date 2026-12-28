from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.storage.models import Record


def now() -> datetime:
    return datetime.now(UTC)


async def get(
    db: AsyncSession, owner: UUID, kind: str, key: str, *, lock: bool = False
) -> Record | None:
    stmt = select(Record).where(Record.owner_id == owner, Record.kind == kind, Record.key == key)
    return await db.scalar(stmt.with_for_update() if lock else stmt)


async def records(
    db: AsyncSession, owner: UUID, kind: str, *, active: bool = False
) -> list[Record]:
    stmt = select(Record).where(Record.owner_id == owner, Record.kind == kind)
    if active:
        stmt = stmt.where(Record.state == "active")
    return list(await db.scalars(stmt.order_by(Record.created_at.desc(), Record.key)))


async def create(
    db: AsyncSession,
    owner: UUID,
    kind: str,
    key: str,
    data: dict[str, Any],
    *,
    state: str = "active",
    due: datetime | None = None,
) -> Record:
    # Replaying an event must not create a second action.
    stmt = insert(Record).values(
        owner_id=owner, kind=kind, key=key, data=data, state=state, due=due
    )
    row = await db.scalar(
        stmt.on_conflict_do_nothing(constraint="uq_record_owner_kind_key").returning(Record)
    )
    if row is None:
        row = await get(db, owner, kind, key, lock=True)
    assert row is not None
    return row


def change(row: Record, **values: Any) -> None:
    row.data = {**row.data, **values}
    row.revision += 1
