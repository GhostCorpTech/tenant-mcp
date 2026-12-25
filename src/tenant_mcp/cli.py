"""Command line.

dev      local MCP server with sample data and no authentication
serve    one replica of the MCP server
idp      sign-in and consent pages for Hydra
demo     API of the public demo
keys     access keys of the demo: create, list, revoke, extend
migrate  database schema, roles and, for a local installation, sample accounts
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import logging
import os
import secrets
import sys
from collections.abc import Mapping, Sequence

import psycopg
import uvicorn
from psycopg import sql

from tenant_mcp import provision, sample_data, telemetry
from tenant_mcp.config import ConfigError, ServerSettings
from tenant_mcp.db import Database, migrate, role_dsn
from tenant_mcp.demo.access import AccessStore
from tenant_mcp.demo.app import build_demo
from tenant_mcp.demo.settings import DemoSettings
from tenant_mcp.idp.app import IdpSettings, build_idp
from tenant_mcp.idp.passwords import hash_password
from tenant_mcp.server.app import CrmServer
from tenant_mcp.server.http import build_app
from tenant_mcp.server.requests import Principal
from tenant_mcp.server.toolset_task import TASK_TOOLSET

DEV_SUBJECT = "local-dev"
DEV_PASSWORDS = {"crm_app": "crm-app-dev", "crm_admin": "crm-admin-dev"}
# Roles whose passwords `migrate` sets, and the variables that hold them.
ROLE_PASSWORDS = {
    "crm_app": "CRM_APP_PASSWORD",
    "crm_admin": "CRM_ADMIN_PASSWORD",
    "idp_app": "IDP_APP_PASSWORD",
    "demo_app": "DEMO_APP_PASSWORD",
}
READ, WRITE = "crm:read", "crm:write"
SAMPLE_ACCOUNTS = (
    # user name, company, scopes
    ("alice", "Acme", [READ, WRITE]),
    ("victor", "Acme", [READ]),
    ("bob", "Globex", [READ, WRITE]),
)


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
            identify=lambda: Principal(DEV_SUBJECT, "dev", frozenset({READ, WRITE})),
            state_keys=[secrets.token_hex(32)],
        )
        app = server.mcp.streamable_http_app(stateless_http=True, json_response=True)
        # Loopback only: there is no authentication in this mode.
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        print(f"MCP endpoint: http://127.0.0.1:{port}/mcp (no auth, sample data)", file=sys.stderr)
        await uvicorn.Server(config).serve()


async def _migrate(env: Mapping[str, str], *, sample: bool) -> None:
    dsn = env["SUPERUSER_DATABASE_URL"]
    passwords = {role: env[name] for role, name in ROLE_PASSWORDS.items() if env.get(name)}
    applied = await migrate(dsn, passwords=passwords)
    print(f"migrations applied: {', '.join(applied) or 'none'}")
    if password := env.get("HYDRA_DB_PASSWORD"):
        await _hydra_database(dsn, password)
    if sample:
        await _sample_accounts(dsn)


async def _hydra_database(dsn: str, password: str) -> None:
    """Hydra keeps its own tables; it gets a database and a role of its own."""
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        cur = await conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'hydra'")
        verb = "ALTER" if await cur.fetchone() else "CREATE"
        await conn.execute(
            sql.SQL("{} ROLE hydra LOGIN PASSWORD {}").format(sql.SQL(verb), sql.Literal(password))
        )
        cur = await conn.execute("SELECT 1 FROM pg_database WHERE datname = 'hydra'")
        if await cur.fetchone() is None:
            await conn.execute("CREATE DATABASE hydra OWNER hydra")


async def _sample_accounts(dsn: str) -> None:
    """Three people in two companies. The password is the user name: for a laptop only."""
    async with await psycopg.AsyncConnection.connect(
        dsn, row_factory=psycopg.rows.dict_row
    ) as conn:
        cur = await conn.execute("SELECT count(*) AS n FROM idp.users")
        row = await cur.fetchone()
        if row and row["n"]:
            return
        tenants = {}
        for name, company, scopes in SAMPLE_ACCOUNTS:
            if company not in tenants:
                tenants[company] = await provision.create_tenant(conn, company)
                await sample_data.fill(conn, tenants[company], today=dt.date.today())
            await provision.add_member(conn, tenants[company], f"user:{name}")
            await conn.execute(
                "INSERT INTO idp.users VALUES (%s, %s, %s, %s, %s)",
                (name, hash_password(name), f"user:{name}", company, scopes),
            )
    print("sample accounts: " + ", ".join(f"{n}/{n} ({c})" for n, c, _ in SAMPLE_ACCOUNTS))


def _serve(app: object, port: int) -> None:
    uvicorn.run(
        app,  # type: ignore[arg-type]
        host="0.0.0.0",  # noqa: S104 - inside a container, published by nginx or compose
        port=port,
        log_level="warning",
        # nginx is the only peer; without this, redirects would lose https.
        proxy_headers=True,
        forwarded_allow_ips="*",
        timeout_graceful_shutdown=10,
    )


def _idp_settings(env: Mapping[str, str]) -> IdpSettings:
    return IdpSettings(
        database_url=env["DATABASE_URL"],
        hydra_admin_url=env["HYDRA_ADMIN_URL"],
        hydra_public_url=env["HYDRA_PUBLIC_URL"],
        resources=frozenset(url.strip() for url in env["OAUTH_RESOURCES"].split(",")),
    )


async def _keys(args: argparse.Namespace, settings: DemoSettings) -> int:
    async with Database(settings.demo_dsn, max_size=1) as db:
        store = AccessStore(
            db,
            server_daily_runs=settings.server_daily_runs,
            daily_budget_usd=settings.daily_budget_usd,
        )
        match args.action:
            case "create":
                key = await store.create(
                    args.label,
                    days=args.days or settings.key_days,
                    daily_limit=args.daily_limit or settings.key_daily_runs,
                )
                print(key)
                if settings.public_url:
                    print(f"{settings.public_url}/#/?key={key}")
                print("Shown once: only its hash is stored.", file=sys.stderr)
            case "list":
                for k in await store.all():
                    print(
                        f"{k.id:>4}  {k.status:<8} {k.used_today:>3}/{k.daily_limit:<3} "
                        f"until {k.expires_at:%Y-%m-%d}  {k.label}"
                    )
            case "revoke":
                if not await store.revoke(args.id):
                    print(f"no active key {args.id}", file=sys.stderr)
                    return 1
                print(f"revoked {args.id}")
            case "extend":
                until = await store.extend(args.id, args.days or settings.key_days)
                if until is None:
                    print(f"no key {args.id}", file=sys.stderr)
                    return 1
                print(f"key {args.id} is valid until {until:%Y-%m-%d}")
    return 0


def _key_commands(keys: argparse.ArgumentParser) -> None:
    actions = keys.add_subparsers(dest="action", required=True, metavar="action")
    create = actions.add_parser("create")
    create.add_argument("--label", required=True, help="who it is for")
    create.add_argument("--days", type=int)
    create.add_argument("--daily-limit", type=int)
    actions.add_parser("list")
    actions.add_parser("revoke").add_argument("id", type=int)
    extend = actions.add_parser("extend")
    extend.add_argument("id", type=int)
    extend.add_argument("--days", type=int)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tenant-mcp", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    dev = commands.add_parser("dev")
    dev.add_argument("--database-url", required=True, help="superuser DSN of a scratch database")
    dev.add_argument("--port", type=int, default=8000)
    commands.add_parser("serve")
    commands.add_parser("idp")
    commands.add_parser("demo")
    _key_commands(commands.add_parser("keys"))
    mig = commands.add_parser("migrate")
    mig.add_argument("--sample-accounts", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"), format="%(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger("httpx2").setLevel("WARNING")
    try:
        match args.command:
            case "dev":
                asyncio.run(_dev(args.database_url, args.port))
            case "serve":
                settings = ServerSettings.from_env()
                telemetry.configure("tenant-mcp")
                _serve(build_app(settings), settings.port)
            case "idp":
                _serve(build_idp(_idp_settings(os.environ)), int(os.environ.get("PORT", "8000")))
            case "demo":
                telemetry.configure("tenant-mcp-demo")
                app = build_demo(DemoSettings.from_env())
                _serve(app, int(os.environ.get("PORT", "8000")))
            case "keys":
                return asyncio.run(_keys(args, DemoSettings.from_env()))
            case "migrate":
                asyncio.run(_migrate(os.environ, sample=args.sample_accounts))
    except ConfigError as exc:
        print(f"configuration: {exc}", file=sys.stderr)
        return 2
    except KeyError as exc:
        print(f"configuration: {exc.args[0]} is not set", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
