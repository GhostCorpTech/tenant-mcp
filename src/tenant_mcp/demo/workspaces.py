"""Temporary companies. Each has an OAuth client of its own, so the agent gets its access the way
any other application would: a token from the authorization server."""

from __future__ import annotations

import datetime as dt
import logging
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, cast

import httpx2

from tenant_mcp import provision, sample_data
from tenant_mcp.crm.store import TABLES
from tenant_mcp.db import Conn, Database
from tenant_mcp.sample_data import Locale

logger = logging.getLogger(__name__)

type Slot = Literal["main", "left", "right"]
LIFETIME = dt.timedelta(hours=24)
NEIGHBOUR = "Neighbour Ltd (demo)"
NAMES: dict[Locale, str] = {"en": "Your test company", "ru": "Ваша тестовая компания"}
CURRENCY: dict[Locale, str] = {"en": "EUR", "ru": "RUB"}
READ, WRITE = "crm:read", "crm:write"


@dataclass(frozen=True, slots=True)
class Workspace:
    slot: Slot
    tenant_id: uuid.UUID
    client_id: str
    client_secret: str = field(repr=False)
    locale: Locale
    expires_at: dt.datetime


class Tokens:
    """Client-credentials tokens, cached until shortly before they expire."""

    def __init__(self, http: httpx2.AsyncClient, token_url: str) -> None:
        self._http = http
        self._url = token_url
        self._cache: dict[tuple[str, str, bool], tuple[float, str]] = {}

    async def get(self, workspace: Workspace, audience: str, *, read_only: bool) -> str:
        key = (workspace.client_id, audience, read_only)
        expires, token = self._cache.get(key, (0.0, ""))
        if expires > time.monotonic():
            return token
        response = await self._http.post(
            self._url,
            data={
                "grant_type": "client_credentials",
                "client_id": workspace.client_id,
                "client_secret": workspace.client_secret,
                "scope": READ if read_only else f"{READ} {WRITE}",
                "audience": audience,
            },
        )
        response.raise_for_status()
        answer = response.json()
        self._cache = {k: v for k, v in self._cache.items() if v[0] > time.monotonic()}
        self._cache[key] = (time.monotonic() + answer["expires_in"] - 30, answer["access_token"])
        return str(answer["access_token"])


class Workspaces:
    def __init__(
        self,
        demo: Database,
        admin: Database,
        hydra: httpx2.AsyncClient,
        audiences: list[str],
    ) -> None:
        self._demo = demo
        self._admin = admin
        self._hydra = hydra
        self._audiences = audiences

    async def get(self, key_id: int, slot: Slot = "main") -> Workspace | None:
        async with self._demo.connection() as conn:
            cur = await conn.execute(
                "SELECT slot, tenant_id, client_id, client_secret, locale, expires_at "
                "FROM demo.workspaces WHERE key_id = %s AND slot = %s AND expires_at > now()",
                (key_id, slot),
            )
            row = await cur.fetchone()
        return Workspace(**row) if row else None

    async def open(self, key_id: int, slot: Slot, locale: Locale) -> Workspace:
        """The live workspace of this key, or a new one."""
        found = await self.get(key_id, slot)
        if found and found.locale == locale:
            return found
        return await self.renew(key_id, slot, locale)

    async def renew(self, key_id: int, slot: Slot, locale: Locale) -> Workspace:
        """Back to the starting data: a new company replaces the old one."""
        await self._drop("key_id = %s AND slot = %s", (key_id, slot))
        client_id, secret = f"demo-{uuid.uuid4()}", secrets.token_urlsafe(32)
        expires = dt.datetime.now(dt.UTC) + LIFETIME
        response = await self._hydra.post(
            "/admin/clients",
            json={
                "client_id": client_id,
                "client_secret": secret,
                "client_name": f"Demo agent ({slot})",
                "grant_types": ["client_credentials"],
                "scope": f"{READ} {WRITE}",
                "audience": self._audiences,
                "token_endpoint_auth_method": "client_secret_post",
            },
        )
        response.raise_for_status()
        async with self._admin.connection() as conn:
            tenant = await provision.create_tenant(
                conn, NAMES[locale], currency=CURRENCY[locale], expires_at=expires
            )
            await provision.add_member(conn, tenant, client_id)
            await sample_data.fill(conn, tenant, today=dt.date.today(), locale=locale)
        async with self._demo.connection() as conn:
            await conn.execute(
                "INSERT INTO demo.workspaces VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (key_id, slot) DO UPDATE SET tenant_id = excluded.tenant_id, "
                "client_id = excluded.client_id, client_secret = excluded.client_secret, "
                "locale = excluded.locale, expires_at = excluded.expires_at",
                (key_id, slot, tenant, client_id, secret, locale, expires),
            )
        return Workspace(slot, tenant, client_id, secret, locale, expires)

    async def remove_expired(self) -> int:
        return await self._drop("expires_at <= now()", ())

    async def _drop(self, condition: str, params: tuple[Any, ...]) -> int:
        async with self._demo.connection() as conn:
            query = (
                f"DELETE FROM demo.workspaces WHERE {condition} "  # noqa: S608 - fixed conditions
                "RETURNING tenant_id, client_id"
            )
            cur = await conn.execute(query.encode(), params)
            rows = await cur.fetchall()
        for row in rows:
            async with self._admin.connection() as conn:
                await provision.delete_tenant(conn, row["tenant_id"])
            answer = await self._hydra.delete(f"/admin/clients/{row['client_id']}")
            if answer.status_code not in (204, 404):
                logger.warning("a demo client was not removed: HTTP %s", answer.status_code)
        return len(rows)

    async def neighbour(self) -> uuid.UUID:
        """A company nobody signs in to: the target for attempts to reach foreign data."""
        async with self._admin.connection() as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('demo.neighbour'))")
            cur = await conn.execute("SELECT id FROM crm.tenants WHERE name = %s", (NEIGHBOUR,))
            row = await cur.fetchone()
            if row:
                return cast(uuid.UUID, row["id"])
            tenant = await provision.create_tenant(conn, NEIGHBOUR)
            await sample_data.fill(conn, tenant, today=dt.date.today())
            return tenant


async def crm_state(conn: Conn, tenant: uuid.UUID) -> dict[str, list[dict[str, Any]]]:
    """All records of a workspace for the right half of the screen."""
    state = {}
    for table in TABLES.values():
        cur = await conn.execute(
            f"SELECT * FROM crm.{table.name} WHERE tenant_id = %s ORDER BY id".encode(),  # noqa: S608
            (tenant,),
        )
        state[table.name] = [
            {k: v for k, v in row.items() if k != "tenant_id"} for row in await cur.fetchall()
        ]
    return state
