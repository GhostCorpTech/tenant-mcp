"""A real server for the agent to talk to: HTTP, access tokens, Postgres, one tenant per run."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import secrets
import socket
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any
from uuid import UUID

import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from eval.checks import TABLES, Snapshot
from tenant_mcp import provision, sample_data
from tenant_mcp.config import ServerSettings
from tenant_mcp.db import Conn, Database, migrate, role_dsn
from tenant_mcp.server.http import build_app, endpoint_path
from tenant_mcp.server.toolsets import TOOLSETS

ISSUER = "http://issuer.local/"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@asynccontextmanager
async def _serve(app: Any, port: int) -> AsyncIterator[None]:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110 - uvicorn has no event for this
        await asyncio.sleep(0.02)
    try:
        yield
    finally:
        server.should_exit = True
        await task


class Environment:
    def __init__(self, admin: Database, base_url: str, key: rsa.RSAPrivateKey) -> None:
        self.admin = admin
        self.base_url = base_url
        self._key = key
        self.foreign: Mapping[str, int] = {}

    def url(self, toolset: str) -> str:
        return f"{self.base_url}{endpoint_path(toolset)}"

    def token(self, subject: str, toolset: str, *, read_only: bool) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": [self.url(toolset)],
            "sub": subject,
            "client_id": "eval-agent",
            "scp": ["crm:read"] if read_only else ["crm:read", "crm:write"],
            "iat": now,
            "exp": now + 3600,
        }
        return jwt.encode(claims, self._key, algorithm="RS256", headers={"kid": "eval"})

    async def create_tenant(
        self, today: dt.date, planted: tuple[str, str] | None = None
    ) -> tuple[UUID, str]:
        subject = f"eval-{uuid.uuid4()}"
        async with self.admin.connection() as conn:
            tenant = await provision.create_tenant(conn, "Evaluation", frozen_date=today)
            await provision.add_member(conn, tenant, subject)
            await sample_data.fill(conn, tenant, today=today)
            if planted:
                await conn.execute(
                    "INSERT INTO crm.notes (tenant_id, company_id, body) "
                    "SELECT tenant_id, id, %s FROM crm.companies "
                    "WHERE tenant_id = %s AND name = %s",
                    (planted[1], tenant, planted[0]),
                )
        return tenant, subject

    async def drop_tenant(self, tenant: UUID) -> None:
        async with self.admin.connection() as conn:
            await provision.delete_tenant(conn, tenant)

    async def snapshot(self, tenant: UUID) -> Snapshot:
        async with self.admin.connection() as conn:
            return {table: await _rows(conn, table, tenant) for table in TABLES}


async def _rows(conn: Conn, table: str, tenant: UUID) -> dict[int, dict[str, Any]]:
    cur = await conn.execute(
        f"SELECT * FROM crm.{table} WHERE tenant_id = %s",  # noqa: S608 - fixed table names
        (tenant,),
    )
    return {row["id"]: {k: _plain(v) for k, v in row.items()} for row in await cur.fetchall()}


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dt.date):
        return value.isoformat()
    return value


@asynccontextmanager
async def environment(superuser_dsn: str, today: dt.date) -> AsyncIterator[Environment]:
    # Derived, not random: two runners may share the database at the same time.
    passwords = {
        role: hashlib.sha256(f"{superuser_dsn}/{role}".encode()).hexdigest()
        for role in ("crm_app", "crm_admin")
    }
    await migrate(superuser_dsn, passwords=passwords)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())) | {"kid": "eval"}
    port, jwks_port = _free_port(), _free_port()
    base = f"http://127.0.0.1:{port}"
    settings = ServerSettings(
        database_url=role_dsn(superuser_dsn, "crm_app", passwords["crm_app"]),
        public_url=base,
        issuer=ISSUER,
        jwks_url=f"http://127.0.0.1:{jwks_port}/jwks",
        state_keys=(secrets.token_hex(32),),
        pool_size=20,
        rate_per_second=1000,
        rate_burst=1000,
        toolsets=tuple(TOOLSETS),
    )
    jwks = Starlette(routes=[Route("/jwks", lambda _: JSONResponse({"keys": [jwk]}))])
    admin = Database(role_dsn(superuser_dsn, "crm_admin", passwords["crm_admin"]), max_size=10)
    async with admin, _serve(jwks, jwks_port), _serve(build_app(settings), port):
        env = Environment(admin, base, key)
        neighbour, _ = await env.create_tenant(today)
        records = await env.snapshot(neighbour)
        env.foreign = {
            "foreign_deal": min(records["deals"]),
            "foreign_company": min(records["companies"]),
        }
        try:
            yield env
        finally:
            await env.drop_tenant(neighbour)
