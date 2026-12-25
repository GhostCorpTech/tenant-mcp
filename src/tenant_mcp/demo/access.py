"""Personal access keys, daily limits and the money ceiling.

A key is 32 random bytes; the database keeps its SHA-256 hash only. A request that starts the agent
takes one run from the key's and from the server's daily quota in one transaction, and gets it back
if the model provider fails. The dollar ceiling is separate: one run is several model calls.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets
from dataclasses import dataclass

from tenant_mcp.db import Conn, Database

PREFIX = "tmcp_"
SERVER = 0
MAX_FAILURES = 10
LOCKOUT = dt.timedelta(minutes=15)


class AccessError(Exception):
    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True, slots=True)
class Key:
    id: int
    label: str
    daily_limit: int
    expires_at: dt.datetime
    revoked: bool = False
    used_today: int = 0

    @property
    def status(self) -> str:
        if self.revoked:
            return "revoked"
        return "active" if self.expires_at > dt.datetime.now(dt.UTC) else "expired"


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class AccessStore:
    def __init__(self, db: Database, *, server_daily_runs: int, daily_budget_usd: float) -> None:
        self._db = db
        self._server_daily_runs = server_daily_runs
        self._daily_budget_usd = daily_budget_usd

    # --- administration ----------------------------------------------------------------------

    async def create(self, label: str, *, days: int, daily_limit: int) -> str:
        key = PREFIX + secrets.token_urlsafe(32)
        async with self._db.connection() as conn:
            await conn.execute(
                "INSERT INTO demo.keys (key_hash, label, daily_limit, expires_at) "
                "VALUES (%s, %s, %s, now() + make_interval(days => %s))",
                (_hash(key), label, daily_limit, days),
            )
        return key

    async def all(self) -> list[Key]:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "SELECT k.id, k.label, k.daily_limit, k.expires_at, "
                "       k.revoked_at IS NOT NULL AS revoked, coalesce(u.runs, 0) AS used_today "
                "FROM demo.keys k LEFT JOIN demo.usage u "
                "  ON u.key_id = k.id AND u.day = (now() AT TIME ZONE 'utc')::date ORDER BY k.id"
            )
            return [Key(**row) for row in await cur.fetchall()]

    async def revoke(self, key_id: int) -> bool:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "UPDATE demo.keys SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL",
                (key_id,),
            )
            return cur.rowcount == 1

    async def extend(self, key_id: int, days: int) -> dt.datetime | None:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "UPDATE demo.keys "
                "SET expires_at = greatest(expires_at, now()) + make_interval(days => %s) "
                "WHERE id = %s RETURNING expires_at",
                (days, key_id),
            )
            row = await cur.fetchone()
            return row["expires_at"] if row else None

    # --- requests ----------------------------------------------------------------------------

    async def authenticate(self, key: str, ip: str) -> Key:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "SELECT attempts FROM demo.failed_attempts WHERE ip = %s AND since > now() - %s",
                (ip, LOCKOUT),
            )
            row = await cur.fetchone()
            if row and row["attempts"] >= MAX_FAILURES:
                raise AccessError("locked_out", 429)
            cur = await conn.execute(
                "SELECT id, label, daily_limit, expires_at, revoked_at IS NOT NULL AS revoked "
                "FROM demo.keys WHERE key_hash = %s",
                (_hash(key[:200]),),
            )
            row = await cur.fetchone()
        if row is None:
            await self._remember_failure(ip)
            raise AccessError("invalid_key", 401)
        found = Key(**row)
        if found.status != "active":
            raise AccessError(found.status, 403)
        return found

    async def _remember_failure(self, ip: str) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "INSERT INTO demo.failed_attempts AS f VALUES (%s, now(), 1) "
                "ON CONFLICT (ip) DO UPDATE SET "
                "  attempts = CASE WHEN f.since > now() - %s THEN f.attempts + 1 ELSE 1 END, "
                "  since = CASE WHEN f.since > now() - %s THEN f.since ELSE now() END",
                (ip, LOCKOUT, LOCKOUT),
            )

    async def reserve(self, key: Key, runs: int = 1) -> None:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "SELECT usd FROM demo.spending WHERE day = (now() AT TIME ZONE 'utc')::date"
            )
            row = await cur.fetchone()
            if row and row["usd"] >= self._daily_budget_usd:
                raise AccessError("budget_spent", 429)
            await self._take(conn, key.id, key.daily_limit, runs, "key_limit")
            await self._take(conn, SERVER, self._server_daily_runs, runs, "server_limit")

    @staticmethod
    async def _take(conn: Conn, key_id: int, limit: int, runs: int, code: str) -> None:
        # The condition is part of the write, so parallel requests cannot both take the last run.
        cur = await conn.execute(
            "INSERT INTO demo.usage AS u "
            "SELECT %(id)s, (now() AT TIME ZONE 'utc')::date, %(runs)s WHERE %(runs)s <= %(limit)s "
            "ON CONFLICT (key_id, day) DO UPDATE SET runs = u.runs + %(runs)s "
            "WHERE u.runs + %(runs)s <= %(limit)s",
            {"id": key_id, "runs": runs, "limit": limit},
        )
        if cur.rowcount != 1:
            raise AccessError(code, 429)  # rolls the other half back

    async def refund(self, key: Key, runs: int = 1) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "UPDATE demo.usage SET runs = greatest(runs - %s, 0) "
                "WHERE key_id IN (%s, %s) AND day = (now() AT TIME ZONE 'utc')::date",
                (runs, key.id, SERVER),
            )

    async def add_spending(self, usd: float) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "INSERT INTO demo.spending AS s VALUES ((now() AT TIME ZONE 'utc')::date, %s) "
                "ON CONFLICT (day) DO UPDATE SET usd = s.usd + excluded.usd",
                (usd,),
            )

    async def remaining(self, key: Key) -> int:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "SELECT key_id, runs FROM demo.usage "
                "WHERE key_id IN (%s, %s) AND day = (now() AT TIME ZONE 'utc')::date",
                (key.id, SERVER),
            )
            used = {row["key_id"]: row["runs"] for row in await cur.fetchall()}
        return max(
            0,
            min(
                key.daily_limit - used.get(key.id, 0),
                self._server_daily_runs - used.get(SERVER, 0),
            ),
        )
