"""One disposable PostgreSQL server per suite and one transaction per test."""

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import URL, delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from assistant.storage.models import (
    BudgetPeriod,
    BudgetReservation,
    Channel,
    ChatSession,
    Conversation,
    Event,
    Message,
    Outbox,
    Owner,
    Record,
    Run,
    UsageRecord,
)

ROOT = Path(__file__).resolve().parents[1]


def docker(*args, env=None):
    return subprocess.check_output(["docker", *args], env=env, text=True, timeout=120).strip()


@pytest.fixture(scope="session")
def database_url():
    # Never take the test target from the application's .env or Compose service.
    settings = {
        "APP_ENV": "testing",
        "POSTGRES_HOST": "127.0.0.1",
        "POSTGRES_DB": "always_on_agent_test",
        "POSTGRES_USER": "test_owner",
        "POSTGRES_PASSWORD": secrets.token_hex(24),
    }
    container = docker(
        "run",
        "--rm",
        "-d",
        "-p",
        "127.0.0.1::5432",
        "-e",
        "POSTGRES_DB",
        "-e",
        "POSTGRES_USER",
        "-e",
        "POSTGRES_PASSWORD",
        "--tmpfs",
        "/var/lib/postgresql/data",
        "postgres:17-alpine",
        env={**os.environ, **settings},
    )
    try:
        port = docker("port", container, "5432/tcp").split(":")[-1]
        settings["POSTGRES_PORT"] = str(int(port))
        for _ in range(60):
            # TCP only becomes available after the image's initialization server exits.
            if (
                subprocess.run(
                    [
                        "docker",
                        "exec",
                        container,
                        "pg_isready",
                        "-q",
                        "-h",
                        "127.0.0.1",
                        "-U",
                        settings["POSTGRES_USER"],
                        "-d",
                        settings["POSTGRES_DB"],
                    ],
                    timeout=10,
                ).returncode
                == 0
            ):
                break
            time.sleep(0.5)
        else:
            pytest.fail("Disposable PostgreSQL did not become ready")

        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env={**os.environ, **settings},
            cwd=ROOT,
            check=True,
            timeout=60,
        )
        yield URL.create(
            "postgresql+asyncpg",
            username=settings["POSTGRES_USER"],
            password=settings["POSTGRES_PASSWORD"],
            host=settings["POSTGRES_HOST"],
            port=int(port),
            database=settings["POSTGRES_DB"],
        )
    finally:
        docker("stop", "--time", "5", container)


@pytest.fixture
async def test_engine(database_url):
    engine = create_async_engine(database_url, hide_parameters=True)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def db_session(test_engine):
    async with test_engine.connect() as connection:
        transaction = await connection.begin()
        try:
            # A session commit releases only a savepoint, preserving test isolation.
            async with AsyncSession(
                bind=connection,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            ) as session:
                yield session
        finally:
            await transaction.rollback()


async def persist(session, row):
    session.add(row)
    await session.flush()
    return row


@pytest.fixture
async def sample_owner(db_session):
    return await persist(db_session, Owner(name="Test owner"))


@pytest.fixture
async def sample_channel(db_session, sample_owner):
    return await persist(
        db_session, Channel(owner=sample_owner, channel_type="cli", external_id="local")
    )


@pytest.fixture
async def sample_event(db_session, sample_owner, sample_channel):
    return await persist(
        db_session,
        Event(
            owner=sample_owner,
            channel=sample_channel,
            event_type="user_message",
            source="cli",
            payload={"text": "hello", "files": [{"id": 1}]},
            deduplication_key="cli:local:1",
        ),
    )


@pytest.fixture
async def sample_run(db_session, sample_event):
    return await persist(db_session, Run(event=sample_event, run_type="echo", attempt_number=1))


@pytest.fixture
async def sample_outbox(db_session, sample_run, sample_channel):
    return await persist(
        db_session,
        Outbox(
            run=sample_run,
            channel=sample_channel,
            payload={"text": "echo", "files": []},
            deduplication_key="reply:1",
        ),
    )


@pytest.fixture
async def committed_owner(test_engine):
    # Both connections must see the owner, so use a real commit and explicit cleanup.
    sessions = async_sessionmaker(test_engine, expire_on_commit=False)
    async with sessions.begin() as session:
        owner = Owner(name="Concurrent worker")
        session.add(owner)
    try:
        yield sessions, owner.id
    finally:
        async with sessions.begin() as session:
            await session.execute(delete(Record).where(Record.owner_id == owner.id))
            event_ids = select(Event.id).where(Event.owner_id == owner.id)
            run_ids = select(Run.id).where(Run.event_id.in_(event_ids))
            holds = select(BudgetReservation.id).where(BudgetReservation.run_id.in_(run_ids))
            conversations = select(Conversation.id).where(Conversation.owner_id == owner.id)
            await session.execute(delete(UsageRecord).where(UsageRecord.reservation_id.in_(holds)))
            await session.execute(
                delete(BudgetReservation).where(BudgetReservation.run_id.in_(run_ids))
            )
            await session.execute(delete(BudgetPeriod).where(~BudgetPeriod.reservations.any()))
            await session.execute(delete(Message).where(Message.event_id.in_(event_ids)))
            await session.execute(
                delete(ChatSession).where(ChatSession.conversation_id.in_(conversations))
            )
            await session.execute(delete(Conversation).where(Conversation.owner_id == owner.id))
            await session.execute(delete(Outbox).where(Outbox.run_id.in_(run_ids)))
            await session.execute(delete(Run).where(Run.event_id.in_(event_ids)))
            await session.execute(delete(Event).where(Event.owner_id == owner.id))
            await session.execute(delete(Channel).where(Channel.owner_id == owner.id))
            await session.execute(delete(Owner).where(Owner.id == owner.id))


@pytest.fixture
def cli_env(database_url):
    return dict(
        os.environ,
        POSTGRES_HOST=database_url.host,
        POSTGRES_PORT=str(database_url.port),
        POSTGRES_USER=database_url.username,
        POSTGRES_PASSWORD=database_url.password,
        POSTGRES_DB=database_url.database,
        APP_ENV="testing",
        CHAT_MODE="echo",
        WORKER_POLL_INTERVAL="0.05",
        LOG_LEVEL="INFO",
        WORKER_CONCURRENCY="1",
        WORKER_LEASE_SECONDS="1",
        WORKER_MAX_RETRIES="3",
    )
