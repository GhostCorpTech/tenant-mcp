"""The demo API with a real MCP server and database, a stand-in for Hydra and a scripted model."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx2
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from tenant_mcp.agent.llm import Price
from tenant_mcp.config import ServerSettings
from tenant_mcp.db import Database, migrate, role_dsn
from tenant_mcp.demo.access import AccessStore
from tenant_mcp.demo.app import build_demo
from tenant_mcp.demo.settings import DemoSettings
from tenant_mcp.server.http import build_app
from tests.conftest import PASSWORDS
from tests.fake_model import Model
from tests.http.conftest import ISSUER, Issuer, free_port, serve


@dataclass
class DemoStack:
    base: str
    model: Model
    access: AccessStore
    db: Database

    async def key(self, *, daily_limit: int = 20, days: int = 30) -> str:
        return await self.access.create("test", days=days, daily_limit=daily_limit)

    def browser(self, key: str) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            base_url=self.base, headers={"Authorization": f"Bearer {key}"}, timeout=30
        )


@pytest.fixture(scope="session")
async def demo_session(migrated_dsn: str, app_dsn: str) -> AsyncIterator[DemoStack]:
    await migrate(migrated_dsn, passwords={"demo_app": "demo-test"})
    mcp_port, fake_port, api_port = free_port(), free_port(), free_port()
    mcp = f"http://127.0.0.1:{mcp_port}"
    issuer = Issuer(resource="unused")
    issuer.add_key("k1")
    model = Model()

    async def token(request: Request) -> Response:
        form = await request.form()
        signed = issuer.token(
            str(form["client_id"]),
            aud=[form["audience"]],
            client_id=form["client_id"],
            scp=str(form["scope"]).split(),
        )
        return JSONResponse({"access_token": signed, "expires_in": 600})

    async def clients(request: Request) -> Response:
        return Response(status_code=204 if request.method == "DELETE" else 201)

    outside = Starlette(
        routes=[
            Route("/jwks", lambda _: JSONResponse(issuer.jwks())),
            Route("/token", token, methods=["POST"]),
            Route("/admin/clients", clients, methods=["POST"]),
            Route("/admin/clients/{id}", clients, methods=["DELETE"]),
            Route("/v1/chat/completions", model.complete, methods=["POST"]),
        ]
    )
    fake = f"http://127.0.0.1:{fake_port}"
    server = ServerSettings(
        database_url=app_dsn,
        public_url=mcp,
        issuer=ISSUER,
        jwks_url=f"{fake}/jwks",
        state_keys=("s" * 32,),
        pool_size=5,
        toolsets=("task", "api"),
    )
    demo_dsn = role_dsn(migrated_dsn, "demo_app", "demo-test")
    settings = DemoSettings(
        demo_dsn=demo_dsn,
        admin_dsn=role_dsn(migrated_dsn, "crm_admin", PASSWORDS["crm_admin"]),
        app_dsn=app_dsn,
        mcp_url=mcp,
        mcp_resource=mcp,
        hydra_admin_url=fake,
        hydra_token_url=f"{fake}/token",
        llm_base_url=f"{fake}/v1",
        llm_api_key="none",
        model="main-model",
        fallback_model="spare-model",
        prices={"main-model": Price(1, 2), "spare-model": Price(10, 20)},
        server_daily_runs=1000,
        answer_timeout_s=5,
    )
    async with (
        Database(demo_dsn, max_size=3) as db,
        serve(outside, fake_port),
        serve(build_app(server), mcp_port),
        serve(build_demo(settings), api_port),
    ):
        store = AccessStore(db, server_daily_runs=1000, daily_budget_usd=1)
        yield DemoStack(f"http://127.0.0.1:{api_port}", model, store, db)


@pytest.fixture
async def demo(demo_session: DemoStack) -> DemoStack:
    demo_session.model.turns.clear()
    demo_session.model.requests.clear()
    async with demo_session.db.connection() as conn:
        for table in ("usage", "spending", "failed_attempts"):
            await conn.execute(f"DELETE FROM demo.{table}")
    return demo_session
