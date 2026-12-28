import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from assistant.channels.console import ConsoleUnavailable, submit
from assistant.storage.models import Channel, Event, Owner

from .console_helpers import close_process, launch


async def test_first_use_duplicate_and_repeat(db_session):
    key = uuid4()
    first = await submit(db_session, "Hello", key)
    assert await submit(db_session, "Hello", key) == first
    assert await submit(db_session, "Hello", uuid4()) != first
    assert await db_session.scalar(select(func.count()).select_from(Owner)) == 1
    assert await db_session.scalar(select(func.count()).select_from(Channel)) == 1
    assert await db_session.scalar(select(func.count()).select_from(Event)) == 2
    with pytest.raises(ValueError):
        await submit(db_session, "different", key)


async def test_disabled_channel(db_session, sample_channel):
    sample_channel.is_active = False
    await db_session.flush()
    with pytest.raises(ConsoleUnavailable):
        await submit(db_session, "Hello", uuid4())


async def test_disabled_owner(db_session, sample_owner):
    sample_owner.is_active = False
    await db_session.flush()
    with pytest.raises(ConsoleUnavailable):
        await submit(db_session, "Hello", uuid4())


async def test_console_pipeline(cli_env, committed_owner):
    proc = await launch(cli_env, "-m", "assistant.cli")
    try:
        output, errors = await asyncio.wait_for(
            proc.communicate(b"\nHello Jashwanth!\nHello again!\n/exit\nignored\n"), 10
        )
        assert proc.returncode == 0, errors
        assert b"Hello" not in errors
        assert cli_env["POSTGRES_PASSWORD"].encode() not in errors
        logs = [json.loads(line) for line in errors.splitlines()]
        assert sum(row["event"] == "delivery.sent" for row in logs) == 2
        assert sum(row["event"] == "event.completed" for row in logs) == 2
        assert output.splitlines() == [
            b"Assistant: Echo: Hello Jashwanth!",
            b"Assistant: Echo: Hello again!",
        ]
    finally:
        await close_process(proc)


async def test_mac_terminal_prompt_and_exit(cli_env, committed_owner):
    import os
    import pty
    import sys

    master, slave = pty.openpty()
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-m",
            "assistant.cli",
            env=cli_env,
            stdin=slave,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(10):
                assert await proc.stdout.readexactly(5) == b"You: "
                os.write(master, b"Hello terminal\n")
                assert await proc.stdout.readline() == b"Assistant: Echo: Hello terminal\n"
                assert await proc.stdout.readexactly(5) == b"You: "
                os.write(master, b"/exit\n")
                assert await proc.wait() == 0
        finally:
            await close_process(proc)
    finally:
        os.close(master)
        os.close(slave)
