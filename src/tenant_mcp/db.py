"""Connection pool, tenant-bound transactions and migrations."""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from importlib import resources
from typing import Any
from uuid import UUID

import psycopg
from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

type Conn = AsyncConnection[DictRow]


class UnknownSubjectError(Exception):
    """The token is valid but its subject belongs to no active tenant."""


@dataclass(frozen=True, slots=True)
class Tenant:
    id: UUID
    name: str
    currency: str
    today: dt.date


class Database:
    def __init__(self, dsn: str, *, min_size: int = 1, max_size: int = 10) -> None:
        self._pool: AsyncConnectionPool[Conn] = AsyncConnectionPool(
            dsn,
            min_size=min_size,
            max_size=max_size,
            open=False,
            timeout=10,
            kwargs={"row_factory": dict_row, "autocommit": True},
            # A connection the database closed (restart, failover) is replaced, not handed out.
            check=AsyncConnectionPool.check_connection,
        )

    async def open(self) -> None:
        await self._pool.open(wait=True, timeout=30)

    async def close(self) -> None:
        await self._pool.close()

    async def __aenter__(self) -> Database:
        await self.open()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Conn]:
        """A transaction with no tenant bound. Row-level security shows it no tenant data."""
        async with self._pool.connection() as conn, conn.transaction():
            yield conn

    @asynccontextmanager
    async def tenant(self, subject: str) -> AsyncIterator[tuple[Conn, Tenant]]:
        """A transaction bound to the tenant the subject belongs to."""
        async with self.connection() as conn:
            cur = await conn.execute("SELECT * FROM crm.bind_subject(%s)", (subject,))
            row = await cur.fetchone()
            if row is None:
                raise UnknownSubjectError
            yield (
                conn,
                Tenant(row["tenant_id"], row["name"], row["currency"], row["today"]),
            )


def _migrations() -> list[tuple[str, str]]:
    folder = resources.files("tenant_mcp") / "migrations"
    files = sorted((f for f in folder.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
    return [(f.name, f.read_text(encoding="utf-8")) for f in files]


async def migrate(dsn: str, *, passwords: dict[str, str] | None = None) -> list[str]:
    """Apply missing migrations and set role passwords. Safe to run from several replicas."""
    applied: list[str] = []
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        await conn.execute("SELECT pg_advisory_lock(hashtext('tenant_mcp.migrate'))")
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS public.schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        cur = await conn.execute("SELECT name FROM public.schema_migrations")
        done = {row[0] for row in await cur.fetchall()}
        for name, body in _migrations():
            if name in done:
                continue
            async with conn.transaction():
                await conn.execute(body.encode())
                await conn.execute("INSERT INTO public.schema_migrations VALUES (%s)", (name,))
            applied.append(name)
        for role, password in (passwords or {}).items():
            await conn.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
    return applied


def role_dsn(dsn: str, user: str, password: str) -> str:
    """The same database under another role."""
    params: dict[str, Any] = psycopg.conninfo.conninfo_to_dict(dsn)
    params.update(user=user, password=password)
    return psycopg.conninfo.make_conninfo(**params)
