import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assistant.core.config import Settings
from assistant.runtime.events import enqueue_event
from assistant.runtime.lifecycle import pause
from assistant.services.maintenance import database_backup, snapshot
from assistant.services.memory import dream
from assistant.services.sites import notify_due
from assistant.services.store import change, create, now
from assistant.services.timers import fire
from assistant.services.updates import offer, release
from assistant.storage.models import Owner, Record

logger = logging.getLogger(__name__)


async def tick(db: AsyncSession, at: datetime) -> None:
    await fire(db, at)
    await notify_due(db, at)
    await db.execute(
        update(Record)
        .where(
            Record.kind == "approval", Record.state.in_(["pending", "authorized"]), Record.due <= at
        )
        .values(state="expired")
    )


async def scheduler(stop: asyncio.Event, sessions: async_sessionmaker[AsyncSession]) -> None:
    while not stop.is_set():
        try:
            async with sessions.begin() as db:
                await tick(db, now())
        except Exception as exc:
            logger.warning("timer failure", extra={"error_type": type(exc)})
        await pause(stop, 2)


async def maintain(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> None:
    at = now()
    async with sessions.begin() as db:
        user = await db.scalar(select(Owner).where(Owner.is_active.is_(True)).limit(1))
        if not user:
            return
        clock = at.astimezone(ZoneInfo(user.timezone))
        work = {
            "dream": (clock - timedelta(hours=3)).date().isoformat(),
            "review": clock.strftime("%Y%m%d%H"),
        }
        if settings.update_repo:
            work["updates"] = f"{clock.date()}-{clock.hour // 6}"
        if settings.backup_key:
            work["database"] = clock.date().isoformat()
    for name, slot in work.items():
        async with sessions.begin() as db:
            row = await create(db, user.id, "periodic", name, {})
            locked = await db.get(Record, row.id, with_for_update=True, populate_existing=True)
            if not locked or locked.data.get("slot") == slot or (locked.due and locked.due > at):
                continue
            locked.due = at + timedelta(minutes=10)
        try:
            if name == "review":
                await snapshot(sessions, settings, user.id)
            elif name == "database":
                await database_backup(settings)
            elif name == "updates":
                info = await release(settings)
                async with sessions.begin() as db:
                    await offer(db, user, info)
            else:
                async with sessions.begin() as db:
                    await dream(db, user.id, Path(settings.workspace_root), user.timezone, at)
        except Exception:
            async with sessions.begin() as db:
                await enqueue_event(
                    db,
                    owner_id=user.id,
                    channel_id=None,
                    source="maintenance",
                    event_type="background_notice",
                    payload={"text": f"{name} failed. Check local setup."},
                    deduplication_key=f"maintenance:{user.id}:{name}:{slot}",
                )
        else:
            async with sessions.begin() as db:
                marker = await db.get(Record, row.id, with_for_update=True)
                if marker:
                    change(marker, slot=slot)
                    marker.due = None


async def upkeep(
    stop: asyncio.Event, sessions: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    while not stop.is_set():
        try:
            await maintain(sessions, settings)
        except Exception as exc:
            logger.warning("maintenance failure", extra={"error_type": type(exc)})
        await pause(stop, 60)
