from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.conninfo import make_conninfo

from assistant.core.config import Settings


@asynccontextmanager
async def checkpoints(settings: Settings) -> AsyncIterator[AsyncPostgresSaver]:
    """Keep LangGraph's own migrations outside Alembic's public schema."""
    dsn = make_conninfo(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_db,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        connect_timeout=5,
        options="-c search_path=agent_graph",
    )
    async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
        await saver.setup()
        yield saver
