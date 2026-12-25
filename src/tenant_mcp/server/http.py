"""The HTTP application one replica serves: an MCP endpoint per tool design, and health."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from psycopg import Error as DatabaseError
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from tenant_mcp.config import ServerSettings
from tenant_mcp.db import Database
from tenant_mcp.server.app import CrmServer, RateLimit
from tenant_mcp.server.auth import (
    JwtVerifier,
    SigningKeys,
    ToolScopeMiddleware,
    principal_from_token,
)
from tenant_mcp.server.requests import AuditEntry, Principal
from tenant_mcp.server.tools import AnyTool
from tenant_mcp.server.toolsets import TOOLSETS

logger = logging.getLogger(__name__)

SCOPES = ["crm:read", "crm:write"]
MAX_BODY_BYTES = 64 * 1024


def endpoint_path(toolset: str) -> str:
    """`/mcp` is the product; the other designs exist for the experiment and the demo."""
    return "/mcp" if toolset == "task" else f"/mcp/{toolset}"


def _endpoint(name: str, settings: ServerSettings, db: Database, keys: SigningKeys) -> Starlette:
    path = endpoint_path(name)
    resource = f"{settings.public_url}{path}"
    crm = CrmServer(
        db,
        TOOLSETS[name],
        identify=principal_from_token,
        state_keys=list(settings.state_keys),
        rate_limit=RateLimit(settings.rate_per_second, settings.rate_burst),
    )

    async def on_denied(principal: Principal, tool: AnyTool) -> None:
        await crm.record(principal, AuditEntry(tool.name, "insufficient_scope"), 0)

    app = crm.mcp.streamable_http_app(
        streamable_http_path=path,
        stateless_http=True,
        json_response=True,
        max_request_body_size=MAX_BODY_BYTES,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[settings.public_host],
            allowed_origins=[settings.public_url],
        ),
        token_verifier=JwtVerifier(keys, issuer=settings.issuer, resource=resource),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(settings.issuer),
            resource_server_url=AnyHttpUrl(resource),
            required_scopes=["crm:read"],
            scopes_supported=SCOPES,
            validate_token_resource=True,
        ),
    )
    # Last in the list is closest to the endpoint: it runs after authentication.
    app.user_middleware.append(
        Middleware(
            ToolScopeMiddleware,
            path=path,
            tools=crm.tools,
            metadata_url=f"{settings.public_url}/.well-known/oauth-protected-resource{path}",
            on_denied=on_denied,
        )
    )
    return app


class _ByPath:
    """Sends each request to the endpoint that declared its exact path."""

    def __init__(self, apps: list[Starlette]) -> None:
        self._routes: dict[str, ASGIApp] = {
            route.path: app for app in apps for route in app.routes if isinstance(route, Route)
        }

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        app = self._routes.get(scope["path"], _not_found)
        await app(scope, receive, send)


_not_found = JSONResponse({"error": "not_found"}, status_code=404)


def build_app(settings: ServerSettings) -> Starlette:
    db = Database(settings.database_url, max_size=settings.pool_size)
    keys = SigningKeys(settings.jwks_url)
    endpoints = [_endpoint(name, settings, db, keys) for name in settings.toolsets]

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(db)
            for app in endpoints:
                await stack.enter_async_context(app.router.lifespan_context(app))
            yield

    async def health(_: Request) -> JSONResponse:
        try:
            async with db.connection() as conn:
                await conn.execute("SELECT 1")
        except (DatabaseError, TimeoutError):
            return JSONResponse({"status": "database unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    app = Starlette(routes=[Route("/healthz", health)], lifespan=lifespan)
    app.router.default = _ByPath(endpoints)
    return app
