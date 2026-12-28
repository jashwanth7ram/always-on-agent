import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update

from assistant.budget.ledger import BudgetStop, balance, period_for, reserve, settle
from assistant.channels.console import submit
from assistant.core.config import Settings
from assistant.models.contracts import GatewayError
from assistant.models.mock import simulate
from assistant.runtime import chat
from assistant.runtime.events import enqueue_event
from assistant.storage.models import (
    BudgetReservation,
    ChatSession,
    Event,
    Message,
    Run,
    UsageRecord,
)


@pytest.fixture
async def terminal(committed_owner, database_url, monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only")
    from assistant.runtime import worker

    sessions, owner = committed_owner
    config = Settings(
        _env_file=None,
        postgres_host=database_url.host,
        postgres_port=database_url.port,
        postgres_user=database_url.username,
        postgres_password=database_url.password,
        postgres_db=database_url.database,
        chat_mode="mock",
    )
    monkeypatch.setattr(worker, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(worker, "settings", config)

    async def queue(text):
        async with sessions.begin() as db:
            return await submit(db, text, uuid4(), mode="mock")

    async def run(text=None):
        if text is not None:
            await queue(text)
        assert await worker.process_next_event("day-two")
        async with sessions() as db:
            results = await db.scalars(
                select(Run)
                .join(Event)
                .where(Event.owner_id == owner)
                .order_by(Run.started_at.desc())
            )
            return next(r.result["text"] for r in results if r.result and "text" in r.result)

    return sessions, queue, run


async def test_restart_expiry_reset_and_commands(terminal):
    sessions, _, run = terminal
    await run("My name is Jashwanth")
    assert "Jashwanth" in await run("What is my name?")
    async with sessions.begin() as db:
        await db.execute(
            update(ChatSession).values(last_active_at=datetime.now(UTC) - timedelta(minutes=60))
        )
    assert "Jashwanth" in await run("What is my name?")
    assert "new session" in await run("/new")
    assert "don't know" in await run("What is my name?")
    assert "4 attempts" in await run("/usage")
    assert "mock" in await run("/status")
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(ChatSession)) == 3
        assert await db.scalar(select(func.count()).select_from(UsageRecord)) == 4


async def test_timeout_carries_only_three_pairs(terminal):
    sessions, _, run = terminal
    await run("My name is Old")
    for i in range(3):
        await run(f"Turn {i}")
    async with sessions.begin() as db:
        await db.execute(
            update(ChatSession).values(last_active_at=datetime.now(UTC) - timedelta(minutes=61))
        )
    assert "don't know" in await run("What is my name?")


async def test_batch_and_reset_boundary(terminal):
    sessions, queue, run = terminal
    for line in ("One", "Two", "/new", "Three"):
        await queue(line)
    assert await run() == "Mock: One\nTwo"
    assert "new session" in await run()
    assert await run() == "Mock: Three"
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(Message)) == 4


async def test_steering(terminal, monkeypatch):
    _, queue, run = terminal
    seen = []

    async def request(self, rows, prompt):
        seen.append(prompt)
        if len(seen) == 1:
            await queue("Correction")
        return simulate([], prompt)

    monkeypatch.setattr(chat.ChatTurn, "request", request)
    assert await run("Original") == "Mock: Original\nCorrection"
    assert seen == ["Original", "Original\nCorrection"]


async def test_background_notice_once(terminal, committed_owner):
    sessions, _, run = terminal
    async with sessions.begin() as db:
        await enqueue_event(
            db,
            owner_id=committed_owner[1],
            channel_id=None,
            event_type="background_notice",
            source="local",
            payload={"text": "Job complete"},
            deduplication_key=str(uuid4()),
        )
    assert "Job complete" in await run("/status")
    assert "Job complete" not in await run("/status")


async def test_budget_denial_never_calls_gateway(terminal, monkeypatch):
    sessions, _, run = terminal
    request = AsyncMock()
    monkeypatch.setattr(chat.ChatTurn, "request", request)
    async with sessions.begin() as db:
        period = await period_for(db, datetime.now(UTC))
        period.stop_usd = Decimal(0)
    assert "limit" in await run("Hello")
    assert "0 attempts" in await run("/usage")
    request.assert_not_awaited()


async def test_retry_uses_new_hold(terminal, monkeypatch):
    _, _, run = terminal
    request = AsyncMock(
        side_effect=[GatewayError("rate_limited", retry_after=0), simulate([], "OK")]
    )
    monkeypatch.setattr(chat.ChatTurn, "request", request)
    assert await run("OK") == "Mock: OK"
    assert "2 attempts" in await run("/usage")


async def test_timeout_keeps_estimate(terminal, monkeypatch):
    sessions, _, run = terminal
    monkeypatch.setattr(chat.ChatTurn, "request", AsyncMock(side_effect=GatewayError("timeout")))
    assert "timeout" in await run("Hello")
    async with sessions.begin() as db:
        period = await period_for(db, datetime.now(UTC))
        assert (await balance(db, period, True)).held > 0
        assert (await balance(db, period, False)).held == 0


async def test_concurrent_reservations(committed_owner):
    sessions, owner = committed_owner
    async with sessions.begin() as db:
        period = await period_for(db, datetime.now(UTC))
        period.stop_usd = Decimal("0.03")
        runs = []
        for _ in range(2):
            event = Event(
                owner_id=owner,
                source="cli",
                payload={},
                event_type="chat_message",
                deduplication_key=str(uuid4()),
            )
            runs.append(Run(event=event, run_type="main_agent", attempt_number=1))
        db.add_all(runs)

    async def compete(run):
        async with sessions.begin() as db:
            return await reserve(db, run, Decimal("0.02"), True)

    results = await asyncio.gather(*(compete(r) for r in runs), return_exceptions=True)
    assert sum(isinstance(x, BudgetStop) for x in results) == 1
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(BudgetReservation)) == 1


async def test_uncertain_cannot_retry(db_session, sample_run):
    hold = await reserve(db_session, sample_run, Decimal("0.01"), True)
    await settle(db_session, hold, None)
    with pytest.raises(BudgetStop, match="unconfirmed"):
        await reserve(db_session, sample_run, Decimal("0.01"), True)


async def test_invalid_output_is_still_billed(terminal, monkeypatch):
    sessions, _, run = terminal
    usage = simulate([], "test").usage
    monkeypatch.setattr(
        chat.ChatTurn, "request", AsyncMock(side_effect=GatewayError("invalid_output", usage=usage))
    )
    assert "invalid_output" in await run("Hello")
    async with sessions.begin() as db:
        period = await period_for(db, datetime.now(UTC))
        account = await balance(db, period, True)
        assert account.spent > 0 and account.held == 0


async def test_task_cap_survives_new_run(db_session, sample_run):
    hold = await reserve(db_session, sample_run, Decimal("0.01"), True)
    await settle(db_session, hold, simulate([], "Hello").usage)
    retry = Run(event_id=sample_run.event_id, run_type="main_agent", attempt_number=2)
    db_session.add(retry)
    await db_session.flush()
    with pytest.raises(BudgetStop, match="Task budget"):
        await reserve(db_session, retry, Decimal("0.03"), True)


async def test_mock_history_excluded_from_live(terminal):
    from assistant.runtime.sessions import history

    sessions, _, run = terminal
    await run("Local only")
    async with sessions() as db:
        current = await db.scalar(select(ChatSession))
        assert await history(db, current, "live") == []
        assert len(await history(db, current, "mock")) == 2


async def test_terminal_process_restart(committed_owner, cli_env):
    from .console_helpers import close_process, launch

    async def send(lines):
        proc = await launch(
            {**cli_env, "CHAT_MODE": "mock", "WORKER_LEASE_SECONDS": "30"}, "-m", "assistant.cli"
        )
        try:
            output, errors = await asyncio.wait_for(proc.communicate(lines + b"/exit\n"), 25)
            assert proc.returncode == 0, errors
            return output
        finally:
            await close_process(proc)

    assert b"Got it." in await send(b"My name is Jashwanth\n")
    output = await send(b"What is my name?\n/new\nWhat is my name?\n/usage\n")
    assert output.count(b"Your name is Jashwanth.") == 1
    assert b"don't know" in output and b"3 attempts" in output


async def test_only_one_chat_writer(terminal):
    from assistant.runtime.events import claim_next_event

    sessions, queue, _ = terminal
    first = await queue("first")
    await queue("second")
    async with sessions.begin() as db:
        claimed = await claim_next_event(db, worker_id="first", lease_seconds=30)
        assert claimed.id == first
    async with sessions.begin() as db:
        assert await claim_next_event(db, worker_id="second", lease_seconds=30) is None
