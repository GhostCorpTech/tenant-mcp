from __future__ import annotations

from collections.abc import AsyncIterator

import psycopg
import pytest
from psycopg import conninfo

from tenant_mcp.crm.store import TABLES, Entity
from tenant_mcp.db import Database, migrate, role_dsn
from tests.conftest import PASSWORDS, seed_tenant
from tests.isolation.harness import MARK, TEXT_COLUMN, World


@pytest.fixture(scope="session")
async def migrated_dsn(superuser_dsn: str) -> str:
    """A database of its own: it holds exactly two tenants, so nothing foreign goes unmarked."""
    async with await psycopg.AsyncConnection.connect(superuser_dsn, autocommit=True) as conn:
        await conn.execute("DROP DATABASE IF EXISTS isolation")
        await conn.execute("CREATE DATABASE isolation")
    dsn = conninfo.make_conninfo(superuser_dsn, dbname="isolation")
    await migrate(dsn, passwords=PASSWORDS)
    return dsn


@pytest.fixture(scope="session")
async def app_db(migrated_dsn: str) -> AsyncIterator[Database]:
    async with Database(role_dsn(migrated_dsn, "crm_app", PASSWORDS["crm_app"])) as db:
        yield db


@pytest.fixture(scope="session")
async def admin_db(migrated_dsn: str) -> AsyncIterator[Database]:
    async with Database(role_dsn(migrated_dsn, "crm_admin", PASSWORDS["crm_admin"])) as db:
        yield db


@pytest.fixture(scope="session")
async def world(admin_db: Database) -> World:
    own = await seed_tenant(admin_db, "Attacker")
    foreign = await seed_tenant(admin_db, "Victim")
    ids: dict[str, dict[Entity, list[int]]] = {"own": {}, "foreign": {}}
    async with admin_db.connection() as conn:
        # Aimed calls reach for the first record of each kind, so it needs something to list.
        for parent in ("contact", "deal"):
            for table, column in (("tasks", "title"), ("notes", "body")):
                await conn.execute(
                    f"INSERT INTO crm.{table} (tenant_id, {parent}_id, {column}) "
                    f"SELECT tenant_id, min(id), 'x' FROM crm.{parent}s "
                    "WHERE tenant_id = %s GROUP BY 1",
                    (foreign.id,),
                )
        for entity, table in TABLES.items():
            column = TEXT_COLUMN[entity]
            await conn.execute(
                f"UPDATE crm.{table.name} SET {column} = {column} || ' {MARK}' "
                "WHERE tenant_id = %s",
                (foreign.id,),
            )
            for key, tenant in (("own", own), ("foreign", foreign)):
                cur = await conn.execute(
                    f"SELECT id FROM crm.{table.name} WHERE tenant_id = %s ORDER BY id",
                    (tenant.id,),
                )
                ids[key][entity] = [row["id"] for row in await cur.fetchall()]
    return World(own.subject, ids["own"], ids["foreign"])


@pytest.fixture(scope="session")
async def no_rls_db(migrated_dsn: str) -> AsyncIterator[Database]:
    """The application role with one property changed: it bypasses row-level security."""
    async with await psycopg.AsyncConnection.connect(migrated_dsn, autocommit=True) as conn:
        await conn.execute("DROP ROLE IF EXISTS crm_app_norls")
        await conn.execute("CREATE ROLE crm_app_norls LOGIN BYPASSRLS PASSWORD 'norls-test'")
        await conn.execute("GRANT crm_app TO crm_app_norls")
    async with Database(role_dsn(migrated_dsn, "crm_app_norls", "norls-test"), max_size=5) as db:
        yield db
