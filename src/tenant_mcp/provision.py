"""Creating and removing tenants. Runs as `crm_admin`, which the MCP server never gets."""

from __future__ import annotations

import datetime as dt
from uuid import UUID

from tenant_mcp.db import Conn


async def create_tenant(
    conn: Conn,
    name: str,
    *,
    currency: str = "USD",
    frozen_date: dt.date | None = None,
    expires_at: dt.datetime | None = None,
) -> UUID:
    cur = await conn.execute(
        "INSERT INTO crm.tenants (name, currency, frozen_date, expires_at) "
        "VALUES (%s, %s, %s, %s) RETURNING id",
        (name, currency, frozen_date, expires_at),
    )
    row = await cur.fetchone()
    assert row is not None
    tenant_id: UUID = row["id"]
    return tenant_id


async def add_member(conn: Conn, tenant_id: UUID, subject: str) -> None:
    await conn.execute(
        "INSERT INTO crm.members (subject, tenant_id) VALUES (%s, %s)", (subject, tenant_id)
    )


async def delete_tenant(conn: Conn, tenant_id: UUID) -> None:
    await conn.execute("DELETE FROM crm.tenants WHERE id = %s", (tenant_id,))


async def clear_records(conn: Conn, tenant_id: UUID) -> None:
    """Remove the CRM records of a tenant and keep the tenant and its members."""
    for table in ("notes", "tasks", "deals", "contacts", "companies"):
        await conn.execute(
            f"DELETE FROM crm.{table} WHERE tenant_id = %s",  # noqa: S608 - fixed names above
            (tenant_id,),
        )
