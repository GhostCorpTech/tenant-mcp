"""Fixtures against a real Postgres.

Set TEST_DATABASE_URL to a superuser DSN of an empty database to skip starting a container.
"""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from uuid import UUID

import pytest
from psycopg import conninfo

from tenant_mcp import provision, sample_data
from tenant_mcp.db import Database, migrate, role_dsn

TODAY = dt.date(2026, 12, 1)
PASSWORDS = {"crm_app": "app-test", "crm_admin": "admin-test"}


@pytest.fixture(scope="session")
def superuser_dsn() -> Iterator[str]:
    if dsn := os.environ.get("TEST_DATABASE_URL"):
        yield dsn
        return
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:18-alpine", driver=None) as container:
        yield container.get_connection_url()


@pytest.fixture(scope="session")
async def migrated_dsn(superuser_dsn: str) -> str:
    await migrate(superuser_dsn, passwords=PASSWORDS)
    return superuser_dsn


@pytest.fixture(scope="session")
async def app_dsn(migrated_dsn: str) -> str:
    return role_dsn(migrated_dsn, "crm_app", PASSWORDS["crm_app"])


@pytest.fixture(scope="session")
async def app_db(app_dsn: str) -> AsyncIterator[Database]:
    """What the server uses: the role without BYPASSRLS."""
    async with Database(app_dsn, max_size=5) as db:
        yield db


@pytest.fixture(scope="session")
async def admin_db(migrated_dsn: str) -> AsyncIterator[Database]:
    dsn = role_dsn(migrated_dsn, "crm_admin", PASSWORDS["crm_admin"])
    async with Database(dsn, max_size=3) as db:
        yield db


@dataclass(frozen=True)
class SeededTenant:
    id: UUID
    subject: str


async def seed_tenant(admin_db: Database, name: str) -> SeededTenant:
    async with admin_db.connection() as conn:
        tenant_id = await provision.create_tenant(conn, name, frozen_date=TODAY)
        await provision.add_member(conn, tenant_id, f"user-{tenant_id}")
        await sample_data.fill(conn, tenant_id, today=TODAY)
    return SeededTenant(tenant_id, f"user-{tenant_id}")


@pytest.fixture
async def acme(admin_db: Database) -> SeededTenant:
    return await seed_tenant(admin_db, "Acme")


@pytest.fixture
async def globex(admin_db: Database) -> SeededTenant:
    return await seed_tenant(admin_db, "Globex")


def with_options(dsn: str, **params: str) -> str:
    return conninfo.make_conninfo(dsn, **params)
