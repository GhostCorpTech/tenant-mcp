from __future__ import annotations

from typing import Any

import pytest
from mcp import Client
from mcp.server import Server
from mcp.types import CallToolResult

from tenant_mcp.db import Database
from tenant_mcp.server.app import CrmServer
from tenant_mcp.server.requests import Principal
from tenant_mcp.server.tools import Toolset
from tenant_mcp.server.toolset_task import TASK_TOOLSET
from tests.conftest import SeededTenant


class Caller:
    """Opens a client per call: the protocol is stateless, so nothing may depend on a session."""

    def __init__(self, server: Server[Any]) -> None:
        self.server = server

    async def raw(self, name: str, /, **arguments: Any) -> CallToolResult:
        async with Client(self.server) as client:
            return await client.call_tool(name, arguments)

    async def ok(self, name: str, /, **arguments: Any) -> Any:
        result = await self.raw(name, **arguments)
        assert not result.is_error, result.content
        return result.structured_content

    async def error(self, name: str, /, **arguments: Any) -> str:
        result = await self.raw(name, **arguments)
        assert result.is_error
        return result.content[0].text  # type: ignore[union-attr]


ALL_SCOPES = frozenset({"crm:read", "crm:write"})
STATE_KEY = "k" * 32


def make_server(
    db: Database,
    tenant: SeededTenant,
    *,
    scopes: frozenset[str] = ALL_SCOPES,
    toolset: Toolset = TASK_TOOLSET,
    **options: Any,
) -> CrmServer:
    principal = Principal(tenant.subject, "test-client", scopes)
    return CrmServer(db, toolset, identify=lambda: principal, state_keys=[STATE_KEY], **options)


@pytest.fixture
def crm_server(app_db: Database, acme: SeededTenant) -> CrmServer:
    return make_server(app_db, acme)


@pytest.fixture
def tools(crm_server: CrmServer) -> Caller:
    return Caller(crm_server.mcp)
