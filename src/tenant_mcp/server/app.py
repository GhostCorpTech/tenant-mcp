"""The MCP server: protocol on one side, CRM transactions on the other.

One tool call, in order: scope, arguments, rate limit, then a single database transaction that
holds the tenant binding, the confirmation check, the retry record, the change and its audit entry.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mcp import MCPError
from mcp.server import Server, ServerRequestContext
from mcp.server.caching import CacheHint
from mcp.server.request_state import RequestStateBoundary, RequestStateSecurity
from mcp.types import (
    INVALID_PARAMS,
    MISSING_REQUIRED_CLIENT_CAPABILITY,
    CallToolRequestParams,
    CallToolResult,
    ClientCapabilities,
    ElicitationCapability,
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    FormElicitationCapability,
    InputRequiredResult,
    ListToolsResult,
    MissingRequiredClientCapabilityErrorData,
    PaginatedRequestParams,
    TextContent,
)
from pydantic import ValidationError

from tenant_mcp import __version__
from tenant_mcp.crm.errors import CrmError
from tenant_mcp.crm.queries import CrmQueries
from tenant_mcp.db import Database, UnknownSubjectError
from tenant_mcp.server.requests import (
    CONFIRMATION_TTL_S,
    IDEMPOTENCY_META_KEY,
    AuditEntry,
    Principal,
    RetryKey,
    WriteResults,
    audit_details,
    digest,
)
from tenant_mcp.server.tools import AnyTool, Args, Confirmation, Toolset

logger = logging.getLogger(__name__)

# The list is the same for every caller and changes only with a release.
TOOLS_TTL_MS = 300_000
REPLAYED_META_KEY = "online.ghostcorp/replayed"
STATELESS_REVISION = "2026-07-28"
_QUESTION = "confirm"

REPEAT_NOTICE = (
    "An identical call was made moments ago. This is its result; nothing was created twice. "
    "To create one more on purpose, change an argument."
)
NO_ACCESS = "this account has no active CRM company"


@dataclass(frozen=True, slots=True)
class RateLimit:
    per_second: float = 20
    burst: float = 40


class _AskError(Exception):
    """Unwinds the transaction and turns into a question for the person."""

    def __init__(self, question: Confirmation) -> None:
        super().__init__(question.message)
        self.question = question


class _RefusedError(Exception):
    """A final answer that is not a CRM result."""

    def __init__(self, outcome: str, message: str) -> None:
        super().__init__(message)
        self.outcome = outcome


@dataclass(slots=True)
class _Call:
    ctx: ServerRequestContext[Any]
    params: CallToolRequestParams
    tool: AnyTool
    principal: Principal
    audit: AuditEntry
    started: float

    @property
    def elapsed_ms(self) -> int:
        return round((time.perf_counter() - self.started) * 1000)


def result(data: Any, *, is_error: bool = False, **meta: Any) -> CallToolResult:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=None if isinstance(data, str) else data,
        is_error=is_error,
        _meta=meta or None,
    )


def explain(exc: ValidationError) -> str:
    """Validation problems in words, without echoing the values the caller sent."""
    parts = []
    for error in exc.errors(include_url=False, include_context=False, include_input=False):
        where = ".".join(str(p) for p in error["loc"])
        parts.append(f"{where}: {error['msg']}" if where else error["msg"])
    return "invalid arguments: " + "; ".join(parts)


class CrmServer:
    def __init__(
        self,
        db: Database,
        toolset: Toolset,
        *,
        identify: Callable[[], Principal],
        state_keys: list[str],
        rate_limit: RateLimit | None = None,
    ) -> None:
        self._db = db
        self._identify = identify
        self._limit = rate_limit or RateLimit()
        self.tools = {tool.name: tool for tool in toolset.tools}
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
        # Encrypts requestState and binds it to the caller, the tool, its arguments and a time
        # window. All replicas share the keys, so any of them can take the retry.
        self.mcp.middleware.append(
            RequestStateBoundary(
                RequestStateSecurity(keys=state_keys, ttl=CONFIRMATION_TTL_S),
                default_audience=self.mcp.name,
            )
        )

    async def _list_tools(
        self, ctx: ServerRequestContext[Any], params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        return ListToolsResult(tools=self._listing)

    async def _call_tool(
        self, ctx: ServerRequestContext[Any], params: CallToolRequestParams
    ) -> CallToolResult | InputRequiredResult:
        tool = self.tools.get(params.name)
        if tool is None:
            raise MCPError(code=INVALID_PARAMS, message="Unknown tool")
        principal = self._identify()
        audit = AuditEntry(tool.name)
        call = _Call(ctx, params, tool, principal, audit, time.perf_counter())
        try:
            return await self._run(call)
        except _AskError as exc:
            can_ask = ctx.protocol_version >= STATELESS_REVISION and _elicits(ctx)
            audit.outcome = "confirmation_requested" if can_ask else "confirmation_unavailable"
            await self.record(principal, audit, call.elapsed_ms)
            return _ask(ctx, exc.question)
        except _RefusedError as exc:
            audit.outcome = exc.outcome
            answer = result(str(exc), is_error=exc.outcome != "declined")
        except CrmError as exc:
            audit.outcome = exc.code
            answer = result(str(exc), is_error=True)
        except UnknownSubjectError:
            # No tenant, so no tenant's audit log to write to.
            logger.warning("no tenant for client_id=%s tool=%s", principal.client_id, tool.name)
            return result(NO_ACCESS, is_error=True)
        except Exception:
            await self.record(principal, audit, call.elapsed_ms)
            raise
        await self.record(principal, audit, call.elapsed_ms)
        return answer

    async def _run(self, call: _Call) -> CallToolResult:
        tool, principal, audit = call.tool, call.principal, call.audit
        if tool.scope not in principal.scopes:
            raise _RefusedError("insufficient_scope", missing_scope(tool))
        raw = call.params.arguments or {}
        try:
            args = tool.args.model_validate(raw)
        except ValidationError as exc:
            # Field names in a rejected call come from the caller, so they are not logged either.
            raise _RefusedError("invalid_input", explain(exc)) from None
        audit.details = audit_details(raw)
        await self._take_token(principal)

        async with self._db.tenant(principal.subject) as (conn, tenant):
            crm = CrmQueries(conn, tenant)
            if tool.scope == "crm:read":
                answer = result(await tool.run(crm, args))
                audit.outcome = "ok"
                await audit.write(conn, tenant, principal, call.elapsed_ms)
                return answer
            data, stored = await self._write(
                call, args, crm, WriteResults(conn, tenant, principal.subject)
            )
            audit.outcome = "replayed" if stored else "ok"
            # Same transaction: a change without its audit entry cannot be committed.
            await audit.write(conn, tenant, principal, call.elapsed_ms)
        if not stored:
            return result(data)
        answer = result(data, **{REPLAYED_META_KEY: True})
        if stored.inferred:
            answer.content.append(TextContent(type="text", text=REPEAT_NOTICE))
        return answer

    async def _write(
        self, call: _Call, args: Args, crm: CrmQueries, results: WriteResults
    ) -> tuple[Any, RetryKey | None]:
        """Run a write once. Returns its response and, if it had already run, the matching key."""
        tool = call.tool
        passed = args.model_dump(mode="json", exclude_unset=True)
        consent = _consent(call.params)
        key: RetryKey | None = None
        if consent:
            key = RetryKey.confirmed(consent["nonce"], tool.name, passed)
        elif explicit := (call.ctx.meta or {}).get(IDEMPOTENCY_META_KEY):
            key = RetryKey.explicit(str(explicit), tool.name, passed)
        elif tool.creates and tool.creates(args):
            key = RetryKey.repeat(tool.name, passed)

        # Before the confirmation: a repeated delete no longer finds what it has deleted.
        if key and (response := await results.claim(key)) is not None:
            return response, key
        question = await tool.confirm(crm, args) if tool.confirm else None
        if question and (not consent or consent["matter"] != digest(question.subject_matter)):
            raise _AskError(question)
        response = await tool.run(crm, args)
        if not (tool.creates and tool.creates(args)):
            await results.forget_repeats()
        if key:
            await results.store(key, response)
        return response, None

    async def _take_token(self, principal: Principal) -> None:
        async with self._db.connection() as conn:
            await conn.execute("SET LOCAL synchronous_commit = off")
            cur = await conn.execute(
                "SELECT crm.take_token(%s, %s, %s) AS ok",
                (principal.subject, self._limit.per_second, self._limit.burst),
            )
            row = await cur.fetchone()
        if row and not row["ok"]:
            wait = max(1, round(1 / self._limit.per_second))
            raise _RefusedError(
                "rate_limited", f"too many requests from this company, retry in {wait} s"
            )

    async def record(self, principal: Principal, audit: AuditEntry, elapsed_ms: int) -> None:
        """An audit entry of its own, for calls whose transaction was rolled back or never began."""
        try:
            async with self._db.tenant(principal.subject) as (conn, tenant):
                await audit.write(conn, tenant, principal, elapsed_ms)
        except UnknownSubjectError:
            logger.warning("no tenant for client_id=%s tool=%s", principal.client_id, audit.tool)


def missing_scope(tool: AnyTool) -> str:
    return f"{tool.name} needs the {tool.scope} permission, which this access token does not have"


def _elicits(ctx: ServerRequestContext[Any]) -> bool:
    capabilities = ctx.session.client_capabilities
    return capabilities is not None and capabilities.elicitation is not None


def _ask(
    ctx: ServerRequestContext[Any], question: Confirmation
) -> InputRequiredResult | CallToolResult:
    if ctx.protocol_version < STATELESS_REVISION:
        return result(
            f"{question.message} This needs the person's confirmation, and the client is connected "
            f"over MCP {ctx.protocol_version}, which has no way to ask on this server. "
            f"Nothing was changed. Connect with MCP {STATELESS_REVISION} to do it.",
            is_error=True,
        )
    if not _elicits(ctx):
        needed = ClientCapabilities(
            elicitation=ElicitationCapability(form=FormElicitationCapability())
        )
        raise MCPError(
            code=MISSING_REQUIRED_CLIENT_CAPABILITY,
            message="This action needs a person's confirmation, so the client must support "
            "elicitation",
            data=MissingRequiredClientCapabilityErrorData(required_capabilities=needed).model_dump(
                by_alias=True, exclude_none=True
            ),
        )
    state = {"nonce": secrets.token_urlsafe(16), "matter": digest(question.subject_matter)}
    form = ElicitRequestFormParams(
        message=question.message,
        requested_schema={
            "type": "object",
            "properties": {"confirm": {"type": "boolean", "title": "Yes, do it"}},
            "required": ["confirm"],
        },
    )
    return InputRequiredResult(
        input_requests={_QUESTION: ElicitRequest(params=form)}, request_state=json.dumps(state)
    )


def _consent(params: CallToolRequestParams) -> dict[str, str] | None:
    """The person's "yes" from a retry, or None if there was no question yet.

    `request_state` arrives here already decrypted and verified by the boundary middleware.
    """
    answer = (params.input_responses or {}).get(_QUESTION)
    if params.request_state is None or not isinstance(answer, ElicitResult):
        return None
    if answer.action != "accept" or (answer.content or {}).get("confirm") is not True:
        raise _RefusedError("declined", "The person declined this action. Nothing was changed.")
    state: dict[str, str] = json.loads(params.request_state)
    return state
