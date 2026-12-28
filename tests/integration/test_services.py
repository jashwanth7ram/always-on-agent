from datetime import timedelta
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import func, select

from assistant.core.config import Settings
from assistant.services import memory, timers
from assistant.services.maintenance import bundle, cipher, restore_bundle, snapshot
from assistant.services.policy import Action, apply, propose
from assistant.services.sites import Edit, edit, new_site, notify_due
from assistant.services.store import create, get, now, records
from assistant.storage.models import Channel, Event, Owner, Record


@pytest.fixture
def cfg(tmp_path):
    return Settings(
        _env_file=None,
        postgres_password="test",
        workspace_root=str(tmp_path),
        backup_key=Fernet.generate_key().decode(),
    )


async def test_stale_edit(db_session, sample_owner):
    owner = sample_owner.id
    file = await create(db_session, owner, "file", "a", {"text": "old"})
    action = Action(tool="replace", target="a", content="new", revision=1)
    row = await propose(db_session, owner, "edit", action)
    file.revision = 2
    assert "changed" in await apply(db_session, owner, row, action, True)
    assert file.data["text"] == "old"


@pytest.mark.parametrize("fault", ["expired", "denied", "changed", "owner", "replay"])
async def test_approval_fences(db_session, sample_owner, fault):
    owner = sample_owner.id
    action = Action(tool="simulate", target="test", content="original")
    row = await propose(db_session, owner, "ticket", action)
    if fault == "expired":
        row.due = now() - timedelta(seconds=1)
    if fault == "changed":
        action = action.model_copy(update={"content": "changed"})
    if fault == "replay":
        assert "Completed" in await apply(db_session, owner, row, action, True)
    assert "Completed" not in await apply(
        db_session, uuid4() if fault == "owner" else owner, row, action, fault != "denied"
    )
    assert len(await records(db_session, owner, "simulated_delivery")) == int(fault == "replay")


async def test_recall_correction_forget(db_session, sample_event, tmp_path):
    owner = sample_event.owner_id
    for verb, args in [
        ("remember", "editor vim"),
        ("correct", "editor code"),
        ("forget", "editor"),
    ]:
        event = Event(id=uuid4(), owner_id=owner)
        await memory.edit(db_session, event, verb, args)
        await db_session.flush()
        await memory.dream(db_session, owner, tmp_path, "Asia/Kolkata", now())
        if verb == "correct":
            assert await memory.recall(db_session, owner) == "editor: code"
        if verb == "forget":
            assert not await memory.recall(db_session, owner)
    assert not (tmp_path / "memory/notes/editor.md").exists()
    assert "No new" in await memory.dream(db_session, owner, tmp_path, "Asia/Kolkata", now())
    assert len(await records(db_session, owner, "memory_revision")) == 3


async def test_failed_dream_keeps_cursor(db_session, sample_event, tmp_path, monkeypatch):
    await memory.edit(db_session, sample_event, "remember", "color teal")

    def fail(*args):
        raise OSError()

    monkeypatch.setattr(memory, "write", fail)
    with pytest.raises(OSError):
        await memory.dream(db_session, sample_event.owner_id, tmp_path, "UTC", now())
    row = await get(db_session, sample_event.owner_id, "maintenance", "dream")
    assert "stamp" not in row.data


@pytest.mark.parametrize(
    "profile,spec", [("cron", "0 9 * * * Daily"), ("remind", "5m Once"), ("followup", "1h Review")]
)
async def test_sleep_and_duplicate_ticks(db_session, sample_event, profile, spec):
    start = now()
    await timers.schedule(db_session, sample_event, profile, spec, "Asia/Kolkata", start)
    wake = start + timedelta(days=8)
    assert await timers.fire(db_session, wake) == 1
    assert await timers.fire(db_session, wake) == 0
    assert (
        await db_session.scalar(
            select(func.count()).select_from(Event).where(Event.source == "timer")
        )
        == 1
    )
    row = (await records(db_session, sample_event.owner_id, "timer"))[0]
    assert row.due > wake if profile == "cron" else row.state == "fired"


async def test_condition_waits_for_file(db_session, sample_event):
    start = now()
    await timers.schedule(db_session, sample_event, "watch", "1m done.txt Finish", "UTC", start)
    assert await timers.fire(db_session, start + timedelta(minutes=2)) == 0
    await create(db_session, sample_event.owner_id, "file", "done.txt", {"text": "ok"})
    assert await timers.fire(db_session, start + timedelta(minutes=4)) == 1


async def test_site_isolation_and_debounce(db_session, sample_event):
    owner = sample_event.owner_id
    for key in ["first", "second"]:
        await new_site(db_session, sample_event, key)
    first = await get(db_session, owner, "site", "first")
    at = now()
    edit(first, Edit(operation="save", cents=340, value="Bus", revision=1), at)
    edit(first, Edit(operation="chat", value="change to donut", revision=2), at)
    for i in range(32):
        edit(first, Edit(operation="notify", value=str(i), revision=first.revision), at)
    await db_session.flush()
    assert len(first.data["notes"]) == 30
    await notify_due(db_session, at + timedelta(seconds=9))
    assert first.data["notes"]
    await notify_due(db_session, at + timedelta(seconds=10))
    assert first.data["notes"] == []
    edit(
        first,
        Edit(operation="notify", value="again", revision=first.revision),
        at + timedelta(seconds=13),
    )
    assert first.due == at + timedelta(seconds=70)
    other = await get(db_session, owner, "site", "second")
    assert not other.data["entries"] and other.data["settings"]["chart"] == "bars"
    await db_session.flush()
    db_session.expunge_all()
    saved = await get(db_session, owner, "site", "first")
    assert saved.data["entries"][0]["cents"] == 340
    assert saved.data["settings"]["chart"] == "donut"


async def test_clean_workspace_restore(db_session, sample_event, cfg):
    db = db_session
    await memory.edit(db, sample_event, "remember", "editor VSCode")
    await new_site(db, sample_event, "tracker")
    await timers.schedule(db, sample_event, "cron", "0 9 * * * daily", "Asia/Kolkata", now())
    await create(db, sample_event.owner_id, "timer", "once", {"profile": "remind"})
    await create(db, sample_event.owner_id, "approval", "never", {})
    encrypted = cipher(cfg).encrypt(await bundle(db, sample_event.owner_id, "workspace"))
    new = Owner(name="restored")
    db.add(Channel(owner=new, channel_type="cli", external_id="restored"))
    await db.flush()
    with pytest.raises(InvalidToken):
        await restore_bundle(db, cfg, new.id, "workspace", encrypted[:-8])
    assert await restore_bundle(db, cfg, new.id, "workspace", encrypted) == 3
    assert "VSCode" in await memory.recall(db, new.id)
    restored_timers = await records(db, new.id, "timer")
    assert len(restored_timers) == 1
    assert restored_timers[0].state == "paused"
    assert not await records(db, new.id, "approval")
    assert await get(db, new.id, "site", "tracker")
    with pytest.raises(ValueError):
        await restore_bundle(db, cfg, new.id, "workspace", encrypted)


async def test_empty_backup_skips_second_run(committed_owner, cfg):
    sessions, owner = committed_owner
    assert "Saved" in await snapshot(sessions, cfg, owner)
    assert "No changes" in await snapshot(sessions, cfg, owner)


async def test_telegram_pairing_duplicate_media_and_commands(db_session, sample_owner, cfg):
    from assistant.channels.telegram import ingest

    cfg.telegram_owner_id = 235
    for _ in range(2):
        await ingest(db_session, cfg, 51, "/approve wrong", attachment=True)
    row = (await db_session.scalars(select(Event).where(Event.source == "telegram"))).one()
    assert row.owner_id == sample_owner.id and row.payload["text"] == "/job summary /approve wrong"
    assert (await db_session.get(Channel, row.channel_id)).external_id == "235"


async def test_private_site_routes(db_session, sample_event, cfg, monkeypatch):
    from fastapi import HTTPException
    from pydantic import SecretStr

    from assistant.services import sites

    cfg.site_token = SecretStr("x" * 32)
    monkeypatch.setattr(sites, "get_settings", lambda: cfg)
    await new_site(db_session, sample_event, "demo")
    with pytest.raises(HTTPException) as failure:
        await sites.load("demo", db_session, "bad")
    assert failure.value.status_code == 403
    assert (await sites.load("demo", db_session, "x" * 32))["revision"] == 1
    await sites.new_page(db_session, sample_event, "note", "A note")
    page = await sites.lookup(db_session, "x" * 32, "note")
    with pytest.raises(HTTPException):
        edit(page, Edit(operation="chat", revision=1, value="donut"), now())
    assert sites.public(page)["page"] == "A note"


async def test_commands_approval_once(committed_owner, cfg, monkeypatch):
    from contextlib import asynccontextmanager

    from langgraph.checkpoint.memory import InMemorySaver

    from assistant.channels.console import submit

    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only")
    from assistant.runtime import worker
    from assistant.services import commands

    sessions, owner = committed_owner
    saver = InMemorySaver()

    @asynccontextmanager
    async def checkpoints(settings):
        yield saver

    monkeypatch.setattr(commands, "checkpoints", checkpoints)
    monkeypatch.setattr(worker, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(worker, "settings", cfg)

    async def send(message):
        async with sessions.begin() as db:
            await submit(db, message, uuid4(), mode="mock")
        assert await worker.process_next_event("owner")

    await send("/simulate demo Hello")
    async with sessions() as db:
        ticket = (await records(db, owner, "approval"))[0].key
    await send("/approve " + ticket)
    await send("/approve " + ticket)
    async with sessions() as db:
        assert len(await records(db, owner, "simulated_delivery")) == 1


async def test_responsive_during_job_and_cancel(committed_owner, cfg, monkeypatch):
    import asyncio

    from assistant.channels.console import submit

    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only")
    from assistant.runtime import worker
    from assistant.services import jobs

    sessions, owner = committed_owner
    begun = asyncio.Event()

    async def slow(topic):
        begun.set()
        await asyncio.sleep(30)
        return "Unexpected"

    monkeypatch.setattr(jobs, "research", slow)
    monkeypatch.setattr(worker, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(worker, "settings", cfg)

    async def send(message):
        async with sessions.begin() as db:
            await submit(db, message, uuid4(), mode="mock")
        assert await worker.process_next_event("owner")

    await send("/research Graphs")
    async with asyncio.timeout(7):
        task = asyncio.create_task(worker.process_next_event("specialist"))
        try:
            await begun.wait()
            await send("/timers")
            async with sessions() as db:
                job = (await records(db, owner, "job"))[0]
            await send("/cancel " + job.key)
            assert await task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    async with sessions() as db:
        assert (await db.get(Record, job.id)).state == "cancelled"
        assert not await records(db, owner, "artifact")


async def test_failed_remote_keeps_cursor(committed_owner, cfg, monkeypatch):
    from assistant.services import maintenance

    sessions, owner = committed_owner
    cfg.backup_enabled = True

    async def fail(*args):
        raise OSError("offline")

    monkeypatch.setattr(maintenance, "remote", fail)
    with pytest.raises(OSError):
        await snapshot(sessions, cfg, owner)
    async with sessions() as db:
        assert not await records(db, owner, "snapshot")


async def test_restore_reconciliation_quarantines_effects(
    db_session, sample_outbox, sample_run, sample_event
):
    from sqlalchemy import text

    from assistant.services.maintenance import RECONCILE

    await create(db_session, sample_event.owner_id, "approval", "old", {}, state="pending")
    await create(db_session, sample_event.owner_id, "timer", "old", {})
    for stmt in RECONCILE:
        await db_session.execute(text(stmt))
    await db_session.refresh(sample_outbox)
    await db_session.refresh(sample_event)
    assert sample_outbox.status.value == "unknown"
    assert sample_event.status.value == "cancelled"
    assert (await get(db_session, sample_event.owner_id, "approval", "old")).state == "expired"
    assert (await get(db_session, sample_event.owner_id, "timer", "old")).state == "paused"


async def test_repeated_update_offer(db_session, sample_owner):
    from assistant.services.updates import offer

    for _ in range(2):
        await offer(db_session, sample_owner, ("v1.1", "a" * 40, "New version"))
    assert len(await records(db_session, sample_owner.id, "release")) == 1
    assert await db_session.scalar(select(func.count()).select_from(Event)) == 1
