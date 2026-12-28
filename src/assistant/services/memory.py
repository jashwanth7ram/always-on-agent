"""Only explicit owner edits can promote facts to long-term memory."""

import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.services.policy import NAME, SECRET
from assistant.services.store import change, create, get, now, records
from assistant.storage.models import Event, Message


async def edit(db: AsyncSession, event: Event, verb: str, args: str) -> str:
    key, _, value = args.partition(" ")
    key = key.lower()
    if not re.fullmatch(NAME, key) or ".." in key or SECRET.search(value) or len(value) > 1200:
        raise ValueError("Invalid note")
    row = await get(db, event.owner_id, "memory", key, lock=True)
    if verb in {"forget", "correct"} and (not row or row.state != "active"):
        return "No active note for this topic."
    if verb != "forget" and not value.strip():
        raise ValueError("Missing value")
    if verb == "remember" and row and row.state == "active":
        return "Use /correct to replace the existing note."
    data = {
        "value": "" if verb == "forget" else value,
        "source": str(event.id),
        "confirmed": now().isoformat(),
    }
    if row:
        change(row, **data)
    else:
        row = await create(db, event.owner_id, "memory", key, data)
    row.state = "forgotten" if verb == "forget" else "active"
    await create(
        db,
        event.owner_id,
        "memory_revision",
        event.id.hex,
        {"topic": key, "operation": verb, "revision": row.revision},
    )
    # Prevent previous conversation text from overriding a correction.
    if verb in {"forget", "correct"}:
        from assistant.runtime.sessions import open_session

        await open_session(db, event.owner_id, now(), reset=True)
    return f"{key} {'forgotten' if verb == 'forget' else 'saved'} (revision {row.revision})."


async def recall(db: AsyncSession, owner: UUID, query: str = "", limit: int = 1800) -> str:
    notes = await records(db, owner, "memory", active=True)
    words = set(re.findall(r"\w+", query.lower()))
    notes.sort(
        key=lambda n: len(
            words.intersection(re.findall(r"\w+", n.key + " " + n.data["value"].lower()))
        ),
        reverse=True,
    )
    return "\n".join(f"{note.key}: {note.data['value']}" for note in notes)[:limit]


def write(root: Path, name: str, content: str) -> None:
    path = root / name
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Unsafe export path")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists() and path.read_text() == content:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(content.encode())
    os.replace(tmp.name, path)


def remove_note(root: Path, name: str) -> None:
    if (root / name).resolve().is_relative_to(root.resolve()):
        (root / name).unlink(missing_ok=True)


async def dream(
    db: AsyncSession, owner: UUID, root: Path, zone: str, at: datetime, *, force: bool = False
) -> str:
    await db.execute(text("SELECT pg_advisory_xact_lock(817005)"))
    cursor = await create(db, owner, "maintenance", "dream", {})
    messages = list(
        await db.scalars(
            select(Message)
            .join(Event)
            .where(Event.owner_id == owner)
            .order_by(Message.created_at, Message.position)
        )
    )
    notes = await records(db, owner, "memory")
    stamp = [len(messages), sum(n.revision for n in notes)]
    if not force and (stamp == cursor.data.get("stamp") or stamp == [0, 0]):
        return "No new history."
    logs: dict[str, list[str]] = {}
    for m in messages:
        date = m.created_at.astimezone(ZoneInfo(zone)).date().isoformat()
        logs.setdefault(date, []).append(
            f"**{m.role.value}**\n\n{m.content if not SECRET.search(m.content) else '[redacted]'}"
        )
    for date, entries in logs.items():
        write(root, f"history/{date}.md", "\n\n".join(entries))
    index = []
    for n in notes:
        name = f"memory/notes/{n.key}.md"
        if n.state == "forgotten":
            remove_note(root, name)
            continue
        write(
            root,
            name,
            f"# {n.key}\n\n{n.data['value']}\n\nRevision {n.revision} · {n.data['confirmed']}\n",
        )
        index.append(f"- [{n.key}](notes/{n.key}.md)")
    write(root, "memory/index.md", "\n".join(index)[:2999])
    write(
        root,
        "memory/instructions.md",
        "Use confirmed notes. Never infer a forgotten fact from history.\n",
    )
    change(cursor, stamp=stamp, completed=at.isoformat())
    return f"Consolidated {len(index)} notes and {len(logs)} days."
