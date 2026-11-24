"""Async engine and session factory."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from agentic_core.settings import Settings
from agentic_db.tracing import instrument_engine

#: Value of the ``app.tenant_id`` setting for trusted, cross tenant work
#: (authentication lookups, migrations, the stale run reaper).
SYSTEM_SCOPE = "*"


def create_engine(settings: Settings, *, pooled: bool = True) -> AsyncEngine:
    kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if pooled:
        kwargs |= {
            "pool_size": settings.database_pool_size,
            "max_overflow": settings.database_max_overflow,
            "pool_recycle": 1800,
        }
    else:
        kwargs["poolclass"] = NullPool
    engine = create_async_engine(settings.database_url, **kwargs)
    instrument_engine(engine)
    return engine


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: objects stay usable after commit, which async code
    # needs because attribute refresh would require implicit I/O.
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


def bind_tenant_scope(session: AsyncSession, scope: UUID | str) -> None:
    """Set ``app.tenant_id`` for every transaction of ``session`` (row level security).

    Only called when ``DATABASE_RLS_ENABLED`` is true. The setting is transaction
    local, so it can never leak to another request through the connection pool.
    """
    value = str(scope)

    @event.listens_for(session.sync_session, "after_begin")
    def _set_scope(_session: Session, _transaction: object, connection: Any) -> None:
        connection.execute(
            text("select set_config('app.tenant_id', :scope, true)"), {"scope": value}
        )
