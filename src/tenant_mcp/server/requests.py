"""Bookkeeping around a tool call: audit entries and results kept for safe retries."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from opentelemetry import trace
from psycopg.types.json import Jsonb

from tenant_mcp.crm.errors import InvalidInputError
from tenant_mcp.db import Conn, Tenant

# A client that repeats a request after a dropped connection sends the same value here.
IDEMPOTENCY_META_KEY = "online.ghostcorp/idempotency-key"
KEY_TTL_S = 24 * 3600
# Without a key, an identical "create" call within this window is taken for a repeat.
REPEAT_WINDOW_S = 60
# At least as long as a confirmation stays valid, so one consent works once.
CONFIRMATION_TTL_S = 600


@dataclass(frozen=True, slots=True)
class Principal:
    subject: str
    client_id: str
    scopes: frozenset[str]


def digest(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class RetryKey:
    key: str
    request_hash: str
    ttl_s: int
    inferred: bool = False

    @classmethod
    def explicit(cls, value: str, tool: str, args: Mapping[str, Any]) -> RetryKey:
        return cls(f"key:{digest(value)}", digest([tool, args]), KEY_TTL_S)

    @classmethod
    def confirmed(cls, nonce: str, tool: str, args: Mapping[str, Any]) -> RetryKey:
        return cls(f"confirmation:{nonce}", digest([tool, args]), CONFIRMATION_TTL_S * 2)

    @classmethod
    def repeat(cls, tool: str, args: Mapping[str, Any]) -> RetryKey:
        request = digest([tool, args])
        return cls(f"repeat:{request}", request, REPEAT_WINDOW_S, inferred=True)


class WriteResults:
    """Remembers what a write returned, in the same transaction as the write itself."""

    def __init__(self, conn: Conn, tenant: Tenant, subject: str) -> None:
        self._conn = conn
        self._tenant = tenant.id
        self._subject = subject

    async def claim(self, key: RetryKey) -> Any | None:
        """None: the caller runs the write. Otherwise the stored response of the first run.

        A concurrent repeat blocks on the primary key until the first request commits or rolls
        back, and then sees its result or takes over.
        """
        cur = await self._conn.execute(
            "INSERT INTO crm.write_results AS w "
            "  (tenant_id, subject, key, request_hash, expires_at) "
            "VALUES (%s, %s, %s, %s, now() + make_interval(secs => %s)) "
            "ON CONFLICT (tenant_id, subject, key) DO UPDATE "
            "  SET request_hash = excluded.request_hash, response = NULL, "
            "      expires_at = excluded.expires_at "
            "  WHERE w.expires_at <= now() "
            "RETURNING 1",
            (self._tenant, self._subject, key.key, key.request_hash, key.ttl_s),
        )
        if await cur.fetchone() is not None:
            return None
        cur = await self._conn.execute(
            "SELECT request_hash, response FROM crm.write_results "
            "WHERE tenant_id = %s AND subject = %s AND key = %s",
            (self._tenant, self._subject, key.key),
        )
        row = await cur.fetchone()
        assert row is not None
        if row["request_hash"] != key.request_hash:
            raise InvalidInputError("this idempotency key was used for a different request")
        return row["response"]

    async def store(self, key: RetryKey, response: Any) -> None:
        await self._conn.execute(
            "UPDATE crm.write_results SET response = %s "
            "WHERE tenant_id = %s AND subject = %s AND key = %s",
            (Jsonb(response), self._tenant, self._subject, key.key),
        )

    async def forget_repeats(self) -> None:
        """After a change or a delete, an identical "create" is a new wish, not a repeat."""
        await self._conn.execute(
            "DELETE FROM crm.write_results WHERE tenant_id = %s AND "
            "((subject = %s AND key LIKE 'repeat:%%') OR expires_at < now())",
            (self._tenant, self._subject),
        )


@dataclass(slots=True)
class AuditEntry:
    tool: str
    outcome: str = "error"
    details: dict[str, Any] = field(default_factory=dict)

    async def write(
        self, conn: Conn, tenant: Tenant, principal: Principal, duration_ms: int
    ) -> None:
        await conn.execute(
            "INSERT INTO crm.audit_log "
            "(tenant_id, subject, client_id, tool, outcome, details, trace_id, duration_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                tenant.id,
                principal.subject,
                principal.client_id,
                self.tool,
                self.outcome,
                Jsonb(self.details),
                current_trace_id(),
                duration_ms,
            ),
        )


def current_trace_id() -> str | None:
    context = trace.get_current_span().get_span_context()
    return trace.format_trace_id(context.trace_id) if context.is_valid else None


def audit_details(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Which fields were passed and which records were named. Never the field values."""
    ids: dict[str, Any] = {}
    names: list[str] = []

    def walk(prefix: str, value: Mapping[str, Any]) -> None:
        for name, item in value.items():
            path = f"{prefix}{name}"
            if isinstance(item, Mapping):
                walk(f"{path}.", item)
            elif item is None:
                continue
            elif name in ("id", "ids") or name.endswith(("_id", "_ids")):
                ids[path] = item
            else:
                names.append(path)

    walk("", arguments)
    details: dict[str, Any] = {}
    if ids:
        details["ids"] = ids
    if names:
        details["fields"] = names
    return details
