from collections.abc import AsyncGenerator

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from assistant.core.config import get_settings

settings = get_settings()
database_url = URL.create(
    drivername="postgresql+asyncpg",
    username=settings.postgres_user,
    password=settings.postgres_password.get_secret_value(),
    host=settings.postgres_host,
    port=settings.postgres_port,
    database=settings.postgres_db,
)

# database connection manager
engine = create_async_engine(
    database_url,
    pool_size=5,
    max_overflow=5,
    pool_pre_ping=True,
    pool_timeout=10,
    echo=False,  # Keep SQL and application payloads out of console output.
    hide_parameters=True,
    connect_args={"timeout": 5},
)
# session factory
AsyncSessionLocal = async_sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session
