"""Terminate real worker processes at known transaction boundaries."""

import asyncio
import signal
from uuid import uuid4

import pytest
from sqlalchemy import select

from assistant.channels.console import submit
from assistant.storage.enums import EventStatus, OutboxStatus, RunStatus
from assistant.storage.models import Event, Outbox, Run

from .console_helpers import close_process, launch

# Only the child being killed has these test hooks. No crash switches in application code.
CHILD = """
import asyncio, sys
from assistant.runtime import worker, outbox_worker
from assistant.runtime.handlers.registry import HANDLERS, HandlerRegistration

async def freeze(*args, **kwargs):
    print("checkpoint", flush=True)
    await asyncio.Event().wait()

async def run():
    point = sys.argv[1]
    if point == "claimed":
        HANDLERS["user_message"] = HandlerRegistration("echo", freeze)
    await worker.process_next_event("interrupted")
    if point == "printed":
        outbox_worker.mark_outbox_sent = freeze
        await outbox_worker.process_next_outbox_message("printer")
    await freeze()

asyncio.run(run())
"""


@pytest.mark.parametrize("point", ["claimed", "saved", "printed"])
async def test_restart_after_kill(committed_owner, cli_env, point):
    sessions, _ = committed_owner
    async with sessions.begin() as session:
        event_id = await submit(session, "Recover me", uuid4())

    child = await launch(cli_env, "-c", CHILD, point)
    try:
        before = await asyncio.wait_for(child.stdout.readuntil(b"checkpoint\n"), 8)
        child.kill()
        assert await child.wait() == -signal.SIGKILL
    finally:
        await close_process(child)

    # Let short test leases expire on the real database clock before startup.
    if point != "saved":
        await asyncio.sleep(1.1)

    restarted = await launch(cli_env, "-m", "assistant.cli")
    try:
        expected = OutboxStatus.UNKNOWN if point == "printed" else OutboxStatus.SENT
        async with asyncio.timeout(15):
            while True:
                async with sessions() as check:
                    status = await check.scalar(
                        select(Outbox.status).join(Run).where(Run.event_id == event_id)
                    )
                if status == expected:
                    break
                await asyncio.sleep(0.1)
        output, errors = await asyncio.wait_for(restarted.communicate(b"/exit\n"), 5)
        assert restarted.returncode == 0, errors
        assert (before + output).count(b"Assistant: Echo: Recover me") == 1
        if point == "printed":
            assert not output
    finally:
        await close_process(restarted)

    async with sessions() as check:
        event = await check.get(Event, event_id)
        runs = list(
            await check.scalars(
                select(Run.status).where(Run.event_id == event_id).order_by(Run.attempt_number)
            )
        )
        message = (
            await check.scalars(select(Outbox).join(Run).where(Run.event_id == event_id))
        ).one()
        assert event.status == EventStatus.COMPLETED
        assert runs == (
            [RunStatus.FAILED, RunStatus.COMPLETED] if point == "claimed" else [RunStatus.COMPLETED]
        )
        assert message.attempts == 1 and message.status == expected
        print(f"Crash after {point}: runs={runs}, delivery={message.status}, visible replies=1")


async def test_database_unavailable_then_reconnect(committed_owner, database_url, monkeypatch):
    """Refuse one real connection locally, then reconnect to test PostgreSQL."""
    import asyncpg
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only")
    from assistant.runtime import worker

    sessions, _ = committed_owner
    async with sessions.begin() as seed:
        event_id = await submit(seed, "Database restored", uuid4())

    stop = asyncio.Event()
    calls = []

    async def connect():
        calls.append("connect")
        port = offline_port if len(calls) == 1 else database_url.port
        return await asyncpg.connect(
            database=database_url.database,
            host=database_url.host,
            port=port,
            user=database_url.username,
            password=database_url.password,
        )

    async def backoff(signal, seconds):
        calls.append(seconds)
        if len(calls) > 2:
            signal.set()

    def disconnect(reader, writer):
        writer.close()

    async with await asyncio.start_server(disconnect, "127.0.0.1", 0) as offline:
        offline_port = offline.sockets[0].getsockname()[1]
        engine = create_async_engine(database_url, async_creator=connect)
        monkeypatch.setattr(
            worker, "AsyncSessionLocal", async_sessionmaker(engine, expire_on_commit=False)
        )
        monkeypatch.setattr(worker, "pause", backoff)
        try:
            await asyncio.wait_for(worker.worker_loop("outage", stop), 6)
        finally:
            await engine.dispose()
    assert calls[:3] == ["connect", 5, "connect"]
    async with sessions() as check:
        event = await check.get(Event, event_id)
        assert event.attempts == 1 and event.status == EventStatus.COMPLETED


async def test_idle_workers_only_connect_to_postgres(cli_env):
    script = """
import asyncio, sys
from assistant.runtime.worker import run_workers

def audit(name, args):
    if name == "socket.connect":
        print(args[1], flush=True)

sys.addaudithook(audit)

async def idle():
    stop = asyncio.Event()
    task = asyncio.create_task(run_workers(stop))
    await asyncio.sleep(0.5)
    stop.set()
    await task

asyncio.run(idle())
"""
    proc = await launch(cli_env, "-c", script)
    try:
        output, errors = await asyncio.wait_for(proc.communicate(), 8)
        assert proc.returncode == 0, errors
        target = (cli_env["POSTGRES_HOST"], int(cli_env["POSTGRES_PORT"]))
        assert set(output.decode().splitlines()) == {str(target)}
    finally:
        await close_process(proc)
