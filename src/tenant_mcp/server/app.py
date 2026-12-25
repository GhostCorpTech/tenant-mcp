"""The MCP server: protocol on one side, CRM transactions on the other."""

from __future__ import annotations

import json
import logging
from typing import Any

from mcp import MCPError
from mcp.server import Server, ServerRequestContext
from mcp.server.caching import CacheHint
from mcp.types import (
    INVALID_PARAMS,
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
)
from pydantic import ValidationError

from tenant_mcp import __version__
from tenant_mcp.crm.errors import CrmError
from tenant_mcp.crm.queries import CrmQueries
from tenant_mcp.db import Database
from tenant_mcp.server.tools import Toolset

logger = logging.getLogger(__name__)

# The list is the same for every caller and changes only with a release.
TOOLS_TTL_MS = 300_000


def result(data: Any, *, is_error: bool = False) -> CallToolResult:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=None if isinstance(data, str) else data,
        is_error=is_error,
    )


def explain(exc: ValidationError) -> str:
    """Validation problems in words, without echoing the values the caller sent."""
    parts = []
    for error in exc.errors(include_url=False, include_context=False, include_input=False):
        where = ".".join(str(p) for p in error["loc"])
        parts.append(f"{where}: {error['msg']}" if where else error["msg"])
    return "invalid arguments: " + "; ".join(parts)


class CrmServer:
    def __init__(self, db: Database, toolset: Toolset, *, subject: str) -> None:
        self._db = db
        self._subject = subject
        self._tools = {tool.name: tool for tool in toolset.tools}
        self._listing = [tool.definition() for tool in toolset.tools]
        self.mcp: Server[Any] = Server(
            f"tenant-mcp-{toolset.name}",
            version=__version__,
            instructions=toolset.instructions,
            on_list_tools=self._list_tools,
            on_call_tool=self._call_tool,
            cache_hints={
                "tools/list": CacheHint(ttl_ms=TOOLS_TTL_MS, scope="public"),
                "server/discover": CacheHint(ttl_ms=TOOLS_TTL_MS, scope="public"),
            },
        )

    async def _list_tools(
        self, ctx: ServerRequestContext[Any], params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        return ListToolsResult(tools=self._listing)

    async def _call_tool(
        self, ctx: ServerRequestContext[Any], params: CallToolRequestParams
    ) -> CallToolResult:
        tool = self._tools.get(params.name)
        if tool is None:
            raise MCPError(code=INVALID_PARAMS, message="Unknown tool")
        try:
            args = tool.args.model_validate(params.arguments or {})
        except ValidationError as exc:
            return result(explain(exc), is_error=True)
        try:
            async with self._db.tenant(self._subject) as (conn, tenant):
                return result(await tool.run(CrmQueries(conn, tenant), args))
        except CrmError as exc:
            return result(str(exc), is_error=True)
