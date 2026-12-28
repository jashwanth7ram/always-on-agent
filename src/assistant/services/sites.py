"""A private expense tracker with a narrow, site-local editing API."""

import asyncio
import json
import re
import secrets
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from importlib.resources import files
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.core.config import get_settings
from assistant.runtime.events import enqueue_event
from assistant.services.policy import SECRET
from assistant.services.store import change, create, get, now, records
from assistant.storage.models import Event, Owner, Record


async def get_db() -> AsyncIterator[AsyncSession]:
    from assistant.storage.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        yield session


router = APIRouter()
DB = Annotated[AsyncSession, Depends(get_db)]
TOKEN = Annotated[str, Header(alias="X-Assistant-Key")]
SLUG = r"[a-z][a-z0-9-]{0,39}"


def auth(token: str) -> None:
    expected = get_settings().site_token
    if (
        not expected
        or len(expected.get_secret_value()) < 24
        or not secrets.compare_digest(token.encode(), expected.get_secret_value().encode())
    ):
        raise HTTPException(403, "Private site")


async def owner(db: AsyncSession) -> UUID:
    users = list(await db.scalars(select(Owner.id).where(Owner.is_active.is_(True)).limit(2)))
    if len(users) != 1:
        raise HTTPException(409, "Create the local owner from the console first.")
    return users[0]


async def new_site(db: AsyncSession, event: Event, key: str) -> str:
    if not re.fullmatch(SLUG, key):
        raise ValueError("Invalid site")
    await create(
        db,
        event.owner_id,
        "site",
        key,
        {
            "entries": [],
            "settings": {"chart": "bars", "profile": "local"},
            "channel": str(event.channel_id),
            "thread": str(uuid4()),
            "chat": [],
            "notes": [],
        },
    )
    return f"Open http://127.0.0.1:8000/sites/{key} with your local site key."


async def new_page(db: AsyncSession, event: Event, key: str, body: str) -> str:
    if not re.fullmatch(SLUG, key) or not body or len(body) > 6000:
        raise ValueError("Invalid page")
    if await get(db, event.owner_id, "site", key):
        return "Site already exists."
    await create(
        db,
        event.owner_id,
        "site",
        key,
        {"page": body, "channel": str(event.channel_id), "notes": []},
    )
    return f"Open http://127.0.0.1:8000/sites/{key} with your local site key."


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["save", "set", "notify", "chat"]
    revision: int = Field(ge=1)
    value: str = Field(min_length=1, max_length=180)
    cents: int = Field(default=0, ge=0, le=100_000_000)
    key: Literal["chart", "profile"] = "chart"


def public(row: Record) -> dict[str, Any]:
    if "page" in row.data:
        return {"name": row.key, "revision": row.revision, "page": row.data["page"]}
    return {
        "name": row.key,
        "revision": row.revision,
        **{k: row.data[k] for k in ("entries", "settings", "chat")},
    }


def edit(row: Record, request: Edit, at: datetime) -> None:
    if "page" in row.data:
        raise HTTPException(403, "Read-only page")
    if request.revision != row.revision:
        raise HTTPException(409, "Site changed. Reload first.")
    data = row.data
    value = request.value.strip()
    if not value or SECRET.search(value):
        raise HTTPException(422, "Provide a value.")
    if request.operation == "save":
        if request.cents < 1 or len(data["entries"]) >= 5000:
            raise HTTPException(422, "Invalid amount or tracker full.")
        entry = {"label": value, "cents": request.cents, "date": at.isoformat()}
        change(row, entries=[*data["entries"], entry])
    elif request.operation == "set":
        choices = {"chart": {"bars", "donut"}, "profile": {"local", "concise", "model"}}
        if value not in choices[request.key]:
            raise HTTPException(422, "Unknown setting")
        change(row, settings={**data["settings"], request.key: value})
    elif request.operation == "chat":
        chart = (
            "donut"
            if re.search(r"\b(pie|donut|ring)\b", value, re.I)
            else "bars"
            if re.search(r"\bbars?\b", value, re.I)
            else ""
        )
        total = sum(e["cents"] for e in data["entries"]) / 100
        reply = f"Chart changed to {chart}." if chart else f"Total ₹{total:,.2f}."
        if not chart and data["settings"]["profile"] == "local":
            reply += " Try ‘switch to donut’ or ‘show bars’."
        change(
            row,
            chat=[*data["chat"], [value, reply]][-20:],
            settings={**data["settings"], "chart": chart or data["settings"]["chart"]},
        )
    else:
        change(row, notes=[*data["notes"], value][-30:])
        last = (
            datetime.fromisoformat(data["last"]) if data.get("last") else at - timedelta(minutes=1)
        )
        row.due = max(at + timedelta(seconds=10), last + timedelta(minutes=1))


async def notify_due(db: AsyncSession, at: datetime) -> None:
    for row in await db.scalars(
        select(Record)
        .where(Record.kind == "site", Record.due <= at)
        .with_for_update(skip_locked=True)
    ):
        await enqueue_event(
            db,
            owner_id=row.owner_id,
            channel_id=UUID(row.data["channel"]),
            source="site",
            event_type="reminder",
            payload={"text": row.key + ": " + " · ".join(row.data["notes"])},
            deduplication_key=f"site:{row.id}:{row.revision}",
        )
        change(row, last=at.isoformat(), notes=[])
        row.due = None


@router.get("/sites", response_class=HTMLResponse)
@router.get("/sites/{slug}", response_class=HTMLResponse)
def page(response: Response, slug: str = "") -> str:
    if slug and not re.fullmatch(SLUG, slug):
        raise HTTPException(404)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
    )
    response.headers["Cache-Control"] = "no-store"
    return files("assistant.services").joinpath("tracker.html").read_text()


@router.get("/private/sites")
async def directory(db: DB, token: TOKEN) -> list[str]:
    auth(token)
    return [r.key for r in await records(db, await owner(db), "site")]


async def lookup(db: AsyncSession, token: str, slug: str, lock: bool = False) -> Record:
    auth(token)
    row = await get(db, await owner(db), "site", slug, lock=lock)
    if not row:
        raise HTTPException(404)
    return row


@router.get("/private/sites/{slug}")
async def load(slug: str, db: DB, token: TOKEN) -> dict[str, Any]:
    return public(await lookup(db, token, slug))


@router.post("/private/sites/{slug}")
async def update(slug: str, request: Edit, db: DB, token: TOKEN) -> StreamingResponse:
    row = await lookup(db, token, slug, True)
    edit(row, request, now())
    job_key = None
    if (
        request.operation == "chat"
        and row.data["settings"]["profile"] == "model"
        and not row.data["chat"][-1][1].startswith("Chart changed")
    ):
        job_key = uuid4().hex[:12]
        total = sum(e["cents"] for e in row.data["entries"]) / 100
        # The site sends only its own aggregate and recent messages to a separate thread.
        brief = f"INR total {total:.2f}. Entries {len(row.data['entries'])}. Recent chat: {row.data['chat'][-4:-1]}. Question: {request.value}"
        await create(
            db,
            row.owner_id,
            "job",
            job_key,
            {
                "profile": "site",
                "brief": brief,
                "mode": get_settings().chat_mode,
                "thread": row.data["thread"],
                "site": slug,
                "question": request.value,
                "progress": "Queued",
            },
            state="queued",
            due=now() + timedelta(minutes=5),
        )
        await enqueue_event(
            db,
            owner_id=row.owner_id,
            channel_id=None,
            event_type="specialist",
            source="site",
            payload={"job": job_key},
            deduplication_key=f"site-chat:{row.id}:{row.revision}",
        )
        row.data = {**row.data, "chat": row.data["chat"][:-1]}
    result = public(row)
    user = row.owner_id
    await db.commit()

    async def stream() -> AsyncIterator[str]:
        yield json.dumps({"progress": "Saved"}) + "\n"
        if job_key:
            from assistant.storage.database import AsyncSessionLocal

            for _ in range(100):
                async with AsyncSessionLocal() as check:
                    job = await get(check, user, "job", job_key)
                    if job and job.state in {"completed", "failed", "cancelled"}:
                        final = await get(check, user, "site", slug)
                        assert final
                        yield json.dumps({"progress": job.state}) + "\n"
                        yield json.dumps(public(final)) + "\n"
                        return
                    progress = job.state if job else "waiting"
                yield json.dumps({"progress": progress}) + "\n"
                await asyncio.sleep(1)
            yield json.dumps({"progress": "Still pending. Reload to check."}) + "\n"
        yield json.dumps(result) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson")
