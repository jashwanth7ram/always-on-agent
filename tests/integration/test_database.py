from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from assistant.storage.base import Base


async def test_connectivity(db_session):
    assert await db_session.scalar(text("SELECT 1")) == 1
    assert await db_session.scalar(text("SELECT current_database()")) == "always_on_agent_test"


async def test_tables(db_session):
    connection = await db_session.connection()
    tables = await connection.run_sync(lambda c: inspect(c).get_table_names())
    assert set(tables) == {
        "owners",
        "records",
        "channels",
        "events",
        "runs",
        "outbox",
        "conversations",
        "sessions",
        "messages",
        "budget_periods",
        "budget_reservations",
        "usage_records",
        "alembic_version",
    }


@pytest.fixture
def migration_head():
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    return ScriptDirectory.from_config(config).get_current_head()


async def test_revision(db_session, migration_head):
    versions = await db_session.scalars(text("SELECT version_num FROM alembic_version"))
    assert migration_head and versions.one() == migration_head


async def test_index_columns(db_session):
    def indexes(c):
        inspector = inspect(c)
        return {
            item["name"]: item["column_names"]
            for table in Base.metadata.tables
            for item in inspector.get_indexes(table)
            if not item["unique"]
        }

    connection = await db_session.connection()
    assert await connection.run_sync(indexes) == {
        "ix_record_due": ["state", "due"],
        "ix_budget_reservations_run_id": ["run_id"],
        "ix_budget_reservations_period_status": ["period_id", "status"],
        "ix_conversations_owner_id": ["owner_id"],
        "ix_sessions_conversation_id": ["conversation_id"],
        "ix_channels_owner_id": ["owner_id"],
        "ix_events_owner_id": ["owner_id"],
        "ix_events_channel_id": ["channel_id"],
        "ix_events_status_available_at": ["status", "available_at"],
        "ix_events_status_lease_expires_at": ["status", "lease_expires_at"],
        "ix_runs_status_started_at": ["status", "started_at"],
        "ix_outbox_run_id": ["run_id"],
        "ix_outbox_channel_id": ["channel_id"],
        "ix_outbox_status_available_at": ["status", "available_at"],
        "ix_outbox_status_lease_expires_at": ["status", "lease_expires_at"],
    }


async def test_model_schema_consistency(db_session):
    connection = await db_session.connection()
    differences = await connection.run_sync(
        lambda c: compare_metadata(MigrationContext.configure(c), Base.metadata)
    )
    assert differences == []
