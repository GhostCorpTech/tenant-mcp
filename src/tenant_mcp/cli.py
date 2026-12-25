"""Command line: `tenant-mcp dev` runs the server on this machine without OAuth."""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import secrets
import sys
from collections.abc import Sequence

import uvicorn

from tenant_mcp import provision, sample_data
from tenant_mcp.db import Database, migrate, role_dsn
from tenant_mcp.server.app import CrmServer
from tenant_mcp.server.requests import Principal
from tenant_mcp.server.toolset_task import TASK_TOOLSET

DEV_SUBJECT = "local-dev"
DEV_PASSWORDS = {"crm_app": "crm-app-dev", "crm_admin": "crm-admin-dev"}


async def _dev(dsn: str, port: int) -> None:
    await migrate(dsn, passwords=DEV_PASSWORDS)
    admin_dsn = role_dsn(dsn, "crm_admin", DEV_PASSWORDS["crm_admin"])
    async with Database(admin_dsn) as admin, admin.connection() as conn:
        cur = await conn.execute("SELECT 1 FROM crm.members WHERE subject = %s", (DEV_SUBJECT,))
        if await cur.fetchone() is None:
            tenant_id = await provision.create_tenant(conn, "Local sandbox")
            await provision.add_member(conn, tenant_id, DEV_SUBJECT)
            await sample_data.fill(conn, tenant_id, today=dt.date.today())
    async with Database(role_dsn(dsn, "crm_app", DEV_PASSWORDS["crm_app"])) as db:
        server = CrmServer(
            db,
            TASK_TOOLSET,
            identify=lambda: Principal(DEV_SUBJECT, "dev", frozenset({"crm:read", "crm:write"})),
            state_keys=[secrets.token_hex(32)],
        )
        app = server.mcp.streamable_http_app(stateless_http=True, json_response=True)
        # Loopback only: there is no authentication in this mode.
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        print(f"MCP endpoint: http://127.0.0.1:{port}/mcp (no auth, sample data)", file=sys.stderr)
        await uvicorn.Server(config).serve()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tenant-mcp")
    commands = parser.add_subparsers(dest="command", required=True)
    dev = commands.add_parser("dev", help="local server with sample data and no authentication")
    dev.add_argument("--database-url", required=True, help="superuser DSN of a scratch database")
    dev.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    asyncio.run(_dev(args.database_url, args.port))
    return 0


if __name__ == "__main__":
    sys.exit(main())
