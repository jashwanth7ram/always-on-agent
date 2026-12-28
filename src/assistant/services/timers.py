"""Resolve local wall times, persist UTC instants, and coalesce missed runs."""

import re
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.runtime.events import enqueue_event
from assistant.services.store import change, create, get
from assistant.storage.enums import EventStatus
from assistant.storage.models import Event, Record


def field(spec: str, low: int, high: int) -> set[int]:
    values = set[int]()
    for part in spec.split(","):
        span, slash, step = part.partition("/")
        stride = int(step) if slash else 1
        if span == "*":
            start, end = low, high
        else:
            left, sep, right = span.partition("-")
            start = int(left)
            end = int(right) if sep else start
        if not low <= start <= end <= high or stride <= 0:
            raise ValueError("Invalid schedule")
        values.update(range(start, end + 1, stride))
    return values


def next_cron(spec: str, after: datetime, zone: str) -> datetime:
    minute, hour, day, month, week = spec.split()
    minutes, hours, days, months, weekdays = (
        field(s, a, b)
        for s, a, b in ((minute, 0, 59), (hour, 0, 23), (day, 1, 31), (month, 1, 12), (week, 0, 7))
    )
    if 7 in weekdays:
        weekdays.add(0)
    tz = ZoneInfo(zone)
    local = after.astimezone(tz)
    for offset in range(366 * 8):
        date = local.date() + timedelta(days=offset)
        dom, dow = date.day in days, date.isoweekday() % 7 in weekdays
        matches = (dom or dow) if "*" not in (day, week) else dom and dow
        if date.month not in months or not matches:
            continue
        for h in sorted(hours):
            for m in sorted(minutes):
                target = datetime(date.year, date.month, date.day, h, m, tzinfo=tz)
                if target <= local:
                    continue
                utc = target.astimezone(UTC)
                if utc.astimezone(tz) == target:
                    return utc
    raise ValueError("No matching date")


def instant(spec: str, after: datetime, zone: str) -> datetime:
    match = re.fullmatch(r"([1-9]\d{0,5})([smhdw])", spec)
    if match:
        return after + timedelta(
            seconds=int(match[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[match[2]]
        )
    target = datetime.fromisoformat(spec)
    if not target.tzinfo:
        target = target.replace(tzinfo=ZoneInfo(zone))
    result = target.astimezone(UTC)
    if result <= after or result.astimezone(target.tzinfo) != target:
        raise ValueError("Choose a valid future time")
    return result


async def schedule(
    db: AsyncSession, event: Event, kind: str, args: str, zone: str, at: datetime
) -> str:
    if kind in {"cron", "digest", "weekly"}:
        parts = args.split(maxsplit=5)
        spec = " ".join(parts[:5])
        due = next_cron(spec, at, zone)
        message = parts[5] if len(parts) == 6 else ""
    else:
        spec, _, message = args.partition(" ")
        due = instant(spec, at, zone)
    if not message.strip() or not event.channel_id:
        raise ValueError("Missing message")
    if kind == "watch" and not re.fullmatch(r"[\w.-]{1,60} .+", message):
        raise ValueError("Specify a workspace file and message")
    row = await create(
        db,
        event.owner_id,
        "timer",
        event.id.hex[:12],
        {
            "profile": kind,
            "text": message,
            "spec": spec,
            "zone": zone,
            "channel": str(event.channel_id),
            "mode": event.payload.get("mode", "mock"),
        },
        due=due,
    )
    return f"Scheduled {row.key} for {due.astimezone(ZoneInfo(zone)):%Y-%m-%d %H:%M:%S %Z}."


async def fire(db: AsyncSession, at: datetime) -> int:
    rows = await db.scalars(
        select(Record)
        .where(Record.kind == "timer", Record.state == "active", Record.due <= at)
        .order_by(Record.due)
        .limit(32)
        .with_for_update(skip_locked=True)
    )
    count = 0
    for row in rows:
        assert row.due
        info = row.data
        if info.get("last"):
            last = await db.get(Event, UUID(info["last"]))
            if last and last.status not in {
                EventStatus.COMPLETED,
                EventStatus.FAILED,
                EventStatus.CANCELLED,
            }:
                continue
        message = info["text"]
        if info["profile"] == "watch":
            name, _, message = message.partition(" ")
            if not await get(db, row.owner_id, "file", name):
                row.due = at + timedelta(minutes=1)
                continue
        key = f"timer:{row.id}:{row.due.isoformat()}"
        payload = {
            "text": message,
            "timer": row.key,
            "mode": info["mode"],
            "profile": info["profile"],
        }
        event, created = await enqueue_event(
            db,
            owner_id=row.owner_id,
            channel_id=UUID(info["channel"]),
            event_type="followup"
            if info["profile"] in {"followup", "digest", "weekly"}
            else "reminder",
            source="timer",
            payload=payload,
            deduplication_key=key,
        )
        count += int(created)
        change(row, last=str(event.id), fired_at=at.isoformat())
        if info["profile"] in {"cron", "digest", "weekly"}:
            row.due = next_cron(info["spec"], at, info["zone"])
        else:
            row.state = "fired"
            row.due = None
    return count
