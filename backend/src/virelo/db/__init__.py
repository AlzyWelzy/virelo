# SPDX-License-Identifier: AGPL-3.0-or-later
"""Database engine and per-transaction security context.

Every unit of work runs in one transaction that first sets `virelo.user_id` (and `virelo.is_admin` for
verified superadmin actions). Row-level security policies read these settings, so a bug in an API
permission check still cannot return another workspace's rows.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from virelo.config import get_settings


@lru_cache
def engine() -> AsyncEngine:
    return create_async_engine(
        get_settings().database_url, pool_size=10, max_overflow=20, pool_pre_ping=True, pool_recycle=1800
    )


@lru_cache
def _sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine(), expire_on_commit=False)


@asynccontextmanager
async def db_session(
    user_id: uuid.UUID | None = None, *, is_admin: bool = False
) -> AsyncIterator[AsyncSession]:
    """One transaction with the RLS context set. Commits on success, rolls back on error."""
    async with _sessionmaker()() as session, session.begin():
        await session.execute(
            text("select set_config('virelo.user_id', :u, true), set_config('virelo.is_admin', :a, true)"),
            {"u": str(user_id) if user_id else "", "a": "on" if is_admin else "off"},
        )
        yield session


async def xact_lock(session: AsyncSession, key: str) -> None:
    """A transaction-scoped advisory lock on `key`: serialises check-then-insert sequences (a double click)
    without needing UPDATE rights on any row. Released when the transaction ends."""
    await session.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key})


async def set_actor(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Switch the RLS user inside an open transaction (e.g. after a login identified the user)."""
    await session.execute(text("select set_config('virelo.user_id', :u, true)"), {"u": str(user_id)})
