from collections.abc import AsyncGenerator

from redis.asyncio import Redis
from redis.asyncio.connection import ConnectionPool
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError, TimeoutError
from redis.retry import Retry
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

SETTINGS = get_settings()

TENANT_KEY = "org_id"


@event.listens_for(Session, "after_begin")
def _apply_tenant(session: Session, transaction, connection):
    """set_config(..., true) ends with each transaction; reapply the session's
    org so a refresh or query after commit stays inside the tenant under rls"""
    if TENANT_KEY in session.info:
        connection.execute(
            text("SELECT set_config('app.current_org', :org, true)"),
            {"org": session.info[TENANT_KEY]},
        )

async_engine: AsyncEngine = create_async_engine(
    url=SETTINGS.ASYNC_APP_DB_URL,
    connect_args={
        "server_settings": {
            "timezone": "utc",
            "idle_in_transaction_session_timeout": "90000",
        },
        "statement_cache_size": 0,
    },
    pool_size=10,
    max_overflow=5,
    pool_timeout=10.0,
    pool_pre_ping=True,
)

async_session = async_sessionmaker(
    bind=async_engine,
    autocommit=False,
    autoflush=False,
    class_=AsyncSession,
    expire_on_commit=False,
)

sync_engine: Engine = create_engine(
    url=SETTINGS.SYNC_APP_DB_URL,
    pool_size=10,
    pool_timeout=10.0,
    pool_pre_ping=True,
    max_overflow=5,
    connect_args={"options": "-c timezone=utc"},
)

sync_session = sessionmaker(bind=sync_engine, autocommit=False, autoflush=False)

redis_pool = ConnectionPool.from_url(
    SETTINGS.REDIS_URL,
    decode_responses=True,
    max_connections=50,
    retry=Retry(ExponentialBackoff(cap=1.0, base=0.1), retries=5),
    retry_on_error=[ConnectionError, TimeoutError],
    retry_on_timeout=True,
)

"""
A redis client with:
- a connection pool that maintains a set of live connections
- retry mechanism with exponential backoff and jitters for randomness
"""

redis_client: Redis = Redis(connection_pool=redis_pool)


async def get_session() -> AsyncGenerator[AsyncSession]:
    async with async_session() as session:
        yield session
