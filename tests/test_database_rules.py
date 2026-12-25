"""The database part of isolation: roles, policies, foreign keys, pooled connections."""

from __future__ import annotations

import psycopg
import pytest

from tenant_mcp.db import Database, UnknownSubjectError
from tests.conftest import SeededTenant

COUNT = "SELECT count(*) AS n FROM crm.companies"


async def _count(conn: psycopg.AsyncConnection[dict[str, int]]) -> int:
    row = await (await conn.execute(COUNT)).fetchone()
    assert row is not None
    return row["n"]


async def test_application_role_is_subject_to_rls(app_db: Database) -> None:
    async with app_db.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT rolsuper, rolbypassrls, "
                "  (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                "   WHERE n.nspname = 'crm' AND c.relowner = r.oid) AS owned "
                "FROM pg_roles r WHERE rolname = current_user"
            )
        ).fetchone()
    assert row == {"rolsuper": False, "rolbypassrls": False, "owned": 0}


async def test_every_table_has_forced_rls_and_a_policy(migrated_dsn: str) -> None:
    """Catches a table added later without a policy."""
    async with await psycopg.AsyncConnection.connect(migrated_dsn) as conn:
        cur = await conn.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'crm' AND c.relkind = 'r' AND NOT ("
            "  c.relrowsecurity AND c.relforcerowsecurity"
            "  AND EXISTS (SELECT FROM pg_policy p WHERE p.polrelid = c.oid))"
        )
        assert await cur.fetchall() == []


async def test_no_tenant_bound_means_no_rows(app_db: Database, acme: SeededTenant) -> None:
    async with app_db.connection() as conn:
        assert await _count(conn) == 0


async def test_pooled_connection_does_not_carry_the_tenant_over(
    app_dsn: str, acme: SeededTenant, globex: SeededTenant
) -> None:
    async with Database(app_dsn, max_size=1) as db:  # one connection: every request reuses it
        async with db.tenant(acme.subject) as (conn, tenant):
            assert tenant.id == acme.id
            first_pid = conn.info.backend_pid
            assert await _count(conn) == 24
        async with db.connection() as conn:
            assert conn.info.backend_pid == first_pid
            assert await _count(conn) == 0
        with pytest.raises(UnknownSubjectError):
            async with db.tenant("nobody"):
                pass
        async with db.connection() as conn:
            assert await _count(conn) == 0


async def test_control_session_level_setting_would_leak(app_dsn: str, acme: SeededTenant) -> None:
    """The mistake the previous test guards against: the same setting at session level."""
    async with Database(app_dsn, max_size=1) as db:
        async with db.connection() as conn:
            await conn.execute("SELECT set_config('app.tenant_id', %s, false)", (str(acme.id),))
        async with db.connection() as conn:
            assert await _count(conn) == 24


async def test_failed_request_does_not_leave_the_tenant_bound(
    app_dsn: str, acme: SeededTenant
) -> None:
    async with Database(app_dsn, max_size=1) as db:
        with pytest.raises(psycopg.errors.DivisionByZero):
            async with db.tenant(acme.subject) as (conn, _):
                await conn.execute("SELECT 1/0")
        async with db.connection() as conn:
            assert await _count(conn) == 0


async def _company_of(admin_db: Database, tenant: SeededTenant) -> int:
    async with admin_db.connection() as conn:
        cur = await conn.execute(
            "SELECT min(id) AS id FROM crm.companies WHERE tenant_id = %s", (tenant.id,)
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row["id"])


async def test_foreign_keys_cannot_point_across_tenants(
    app_db: Database, admin_db: Database, acme: SeededTenant, globex: SeededTenant
) -> None:
    foreign = await _company_of(admin_db, globex)
    async with app_db.tenant(acme.subject) as (conn, tenant):
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO crm.deals (tenant_id, company_id, title) VALUES (%s, %s, 'x')",
                    (tenant.id, foreign),
                )


async def test_control_plain_foreign_key_would_accept_a_foreign_row(
    migrated_dsn: str,
    app_db: Database,
    admin_db: Database,
    acme: SeededTenant,
    globex: SeededTenant,
) -> None:
    """Why the keys are composite: a foreign key check ignores row-level security."""
    foreign = await _company_of(admin_db, globex)
    async with await psycopg.AsyncConnection.connect(migrated_dsn, autocommit=True) as conn:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS public.plain_fk "
            "(company_id bigint REFERENCES crm.companies (id) ON DELETE CASCADE)"
        )
        await conn.execute("GRANT INSERT ON public.plain_fk TO crm_app")
        try:
            async with app_db.tenant(acme.subject) as (app, _):
                await app.execute("INSERT INTO public.plain_fk VALUES (%s)", (foreign,))
        finally:
            await conn.execute("DROP TABLE public.plain_fk")


async def test_rls_rejects_writing_into_another_tenant(
    app_db: Database, acme: SeededTenant, globex: SeededTenant
) -> None:
    async with app_db.tenant(acme.subject) as (conn, _):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO crm.companies (tenant_id, name) VALUES (%s, 'x')", (globex.id,)
                )


async def test_membership_of_others_is_hidden(app_db: Database, acme: SeededTenant) -> None:
    async with app_db.tenant(acme.subject) as (conn, _):
        rows = await (await conn.execute("SELECT subject FROM crm.members")).fetchall()
        assert rows == [{"subject": acme.subject}]
        tenants = await (await conn.execute("SELECT id FROM crm.tenants")).fetchall()
        assert tenants == [{"id": acme.id}]
