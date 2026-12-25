"""All SQL of the CRM lives here.

Every statement carries an explicit tenant filter produced by `Crm._scope`. Row-level security
is the second line: `tests/isolation` switches each line off in turn and checks that the other
one holds, and that with both off the tests fail.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from psycopg import errors as pg
from psycopg import sql

from tenant_mcp.crm.errors import InvalidInputError, NotFoundError
from tenant_mcp.db import Conn, Tenant

type Entity = Literal["company", "contact", "deal", "task", "note"]
type Record = dict[str, Any]

STAGES = ("lead", "qualified", "proposal", "negotiation", "won", "lost")
CLOSED_STAGES = ("won", "lost")
MAX_LIMIT = 100


@dataclass(frozen=True, slots=True)
class Table:
    name: str
    columns: tuple[str, ...]
    search: tuple[str, ...]
    refs: Mapping[str, Entity]

    @property
    def ident(self) -> sql.Identifier:
        return sql.Identifier("crm", self.name)


TABLES: dict[Entity, Table] = {
    "company": Table("companies", ("name", "industry", "city"), ("name",), {}),
    "contact": Table(
        "contacts",
        ("company_id", "first_name", "last_name", "position", "email", "phone"),
        ("first_name", "last_name", "email", "phone"),
        {"company_id": "company"},
    ),
    "deal": Table(
        "deals",
        ("company_id", "contact_id", "title", "amount", "stage", "close_date"),
        ("title",),
        {"company_id": "company", "contact_id": "contact"},
    ),
    "task": Table(
        "tasks",
        ("deal_id", "contact_id", "title", "due_date", "done"),
        ("title",),
        {"deal_id": "deal", "contact_id": "contact"},
    ),
    "note": Table(
        "notes",
        ("company_id", "contact_id", "deal_id", "body"),
        ("body",),
        {"company_id": "company", "contact_id": "contact", "deal_id": "deal"},
    ),
}


@dataclass(frozen=True, slots=True)
class Page:
    items: list[Record]
    total: int


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    return value


def _record(row: Mapping[str, Any]) -> Record:
    """JSON-ready record. The tenant id is internal and never leaves the store."""
    return {k: _plain(v) for k, v in row.items() if k not in ("tenant_id", "total_rows")}


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class Crm:
    """CRM operations of one tenant inside one transaction."""

    def __init__(self, conn: Conn, tenant: Tenant) -> None:
        self._conn = conn
        self.tenant = tenant

    @property
    def today(self) -> dt.date:
        return self.tenant.today

    def _scope(self, alias: str = "t") -> sql.Composed:
        """First line of tenant isolation: the filter every statement must include."""
        return sql.SQL("{}.tenant_id = {}").format(
            sql.Identifier(alias), sql.Literal(self.tenant.id)
        )

    async def _rows(
        self, query: sql.Composed, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> list[Record]:
        cur = await self._conn.execute(query, params)
        return [dict(row) for row in await cur.fetchall()]

    # --- reads -------------------------------------------------------------------------------

    async def find(
        self,
        entity: Entity,
        *,
        filters: Mapping[str, Any] | None = None,
        at_least: Mapping[str, Any] | None = None,
        at_most: Mapping[str, Any] | None = None,
        query: str | None = None,
        order_by: str | None = None,
        descending: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> Page:
        table = TABLES[entity]
        where: list[sql.Composable] = [self._scope()]
        params: list[Any] = []
        for comparison, conditions in (("=", filters), (">=", at_least), ("<=", at_most)):
            for column, value in (conditions or {}).items():
                if value is None:
                    continue
                if column not in table.columns:
                    raise InvalidInputError(f"unknown filter {column!r} for {entity}")
                where.append(
                    sql.SQL("t.{} {} %s").format(sql.Identifier(column), sql.SQL(comparison))
                )
                params.append(value)
        if query:
            # Every word must match some searchable column: "anna smith" finds first + last name.
            for word in query.split():
                hits = [
                    sql.SQL("t.{} ILIKE %s").format(sql.Identifier(column))
                    for column in table.search
                ]
                where.append(sql.SQL("({})").format(sql.SQL(" OR ").join(hits)))
                params.extend([_like(word)] * len(hits))
        return await self._page(
            sql.SQL("SELECT t.*, count(*) OVER () AS total_rows FROM {} t WHERE {}").format(
                table.ident, sql.SQL(" AND ").join(where)
            ),
            params,
            order=self._order(table, order_by, descending),
            limit=limit,
            offset=offset,
        )

    @staticmethod
    def _order(table: Table, column: str | None, descending: bool) -> sql.Composable:
        if column is None:
            return sql.SQL("t.id")
        if column not in table.columns:
            raise InvalidInputError(f"cannot sort by {column!r}")
        direction = sql.SQL("DESC") if descending else sql.SQL("ASC")
        return sql.SQL("t.{} {} NULLS LAST, t.id").format(sql.Identifier(column), direction)

    async def _page(
        self,
        query: sql.Composed,
        params: Sequence[Any],
        *,
        order: sql.Composable,
        limit: int,
        offset: int = 0,
    ) -> Page:
        rows = await self._rows(
            sql.SQL("{} ORDER BY {} LIMIT %s OFFSET %s").format(query, order),
            [*params, max(1, min(limit, MAX_LIMIT)), max(0, offset)],
        )
        total = rows[0]["total_rows"] if rows else 0
        return Page([_record(row) for row in rows], total)

    async def get(self, entity: Entity, record_id: int) -> Record:
        rows = await self.get_many(entity, [record_id])
        return rows[0]

    async def get_many(self, entity: Entity, ids: Sequence[int]) -> list[Record]:
        """Records in the order asked for. Any missing one is an error: no silent partials."""
        rows = await self._rows(
            sql.SQL("SELECT t.* FROM {} t WHERE {} AND t.id = ANY(%s)").format(
                TABLES[entity].ident, self._scope()
            ),
            [list(ids)],
        )
        by_id = {row["id"]: _record(row) for row in rows}
        for record_id in ids:
            if record_id not in by_id:
                raise NotFoundError(entity, record_id)
        return [by_id[record_id] for record_id in dict.fromkeys(ids)]

    # --- writes ------------------------------------------------------------------------------

    def _check_columns(self, entity: Entity, fields: Mapping[str, Any]) -> None:
        unknown = set(fields) - set(TABLES[entity].columns)
        if unknown:
            raise InvalidInputError(f"unknown field(s) for {entity}: {', '.join(sorted(unknown))}")

    async def _check_refs(self, entity: Entity, fields: Mapping[str, Any]) -> None:
        for column, target in TABLES[entity].refs.items():
            if fields.get(column) is not None:
                await self.get(target, fields[column])

    async def _write(
        self, entity: Entity, fields: Mapping[str, Any], query: sql.Composed, params: Any
    ) -> list[Record]:
        try:
            async with self._conn.transaction():
                return await self._rows(query, params)
        except pg.ForeignKeyViolation as exc:
            # Only reachable when the referenced row is not visible to this tenant (or vanished
            # after the check above). Same answer as for a missing record.
            for column, target in TABLES[entity].refs.items():
                if (exc.diag.constraint_name or "").endswith(f"_{target}_fk") and fields.get(
                    column
                ):
                    raise NotFoundError(target, fields[column]) from None
            raise
        except pg.CheckViolation as exc:
            raise InvalidInputError(
                _CHECKS.get(exc.diag.constraint_name or "", "invalid value")
            ) from None
        except (pg.NotNullViolation, pg.DataError) as exc:
            missing = exc.diag.column_name
            raise InvalidInputError(
                f"{missing} is required" if missing else "invalid value"
            ) from None

    async def create(self, entity: Entity, fields: Mapping[str, Any]) -> Record:
        fields = {k: v for k, v in fields.items() if v is not None}
        self._check_columns(entity, fields)
        await self._check_refs(entity, fields)
        names = sql.SQL(", ").join(map(sql.Identifier, ["tenant_id", *fields]))
        slots = sql.SQL(", ").join([sql.Placeholder()] * (len(fields) + 1))
        rows = await self._write(
            entity,
            fields,
            sql.SQL("INSERT INTO {} ({}) VALUES ({}) RETURNING *").format(
                TABLES[entity].ident, names, slots
            ),
            [self.tenant.id, *fields.values()],
        )
        return _record(rows[0])

    async def update(self, entity: Entity, record_id: int, fields: Mapping[str, Any]) -> Record:
        return (await self.update_many(entity, [record_id], fields))[0]

    async def update_many(
        self, entity: Entity, ids: Sequence[int], fields: Mapping[str, Any]
    ) -> list[Record]:
        """Change the same fields on several records: all of them or none."""
        if not fields:
            raise InvalidInputError("nothing to change: pass at least one field")
        self._check_columns(entity, fields)
        await self.get_many(entity, ids)
        await self._check_refs(entity, fields)
        assignments = sql.SQL(", ").join(
            sql.SQL("{} = %s").format(sql.Identifier(column)) for column in fields
        )
        rows = await self._write(
            entity,
            fields,
            sql.SQL(
                "UPDATE {} t SET {}, updated_at = now() WHERE {} AND t.id = ANY(%s) RETURNING t.*"
            ).format(TABLES[entity].ident, assignments, self._scope()),
            [*fields.values(), list(ids)],
        )
        return sorted((_record(row) for row in rows), key=lambda r: ids.index(r["id"]))

    async def delete(self, entity: Entity, ids: Sequence[int]) -> int:
        await self.get_many(entity, ids)
        rows = await self._rows(
            sql.SQL("DELETE FROM {} t WHERE {} AND t.id = ANY(%s) RETURNING t.id").format(
                TABLES[entity].ident, self._scope()
            ),
            [list(ids)],
        )
        return len(rows)


_CHECKS = {
    "notes_one_parent": "a note belongs to exactly one of company_id, contact_id, deal_id",
    "deals_amount_check": "amount cannot be negative",
    "companies_name_check": "name cannot be empty",
    "contacts_first_name_check": "first_name cannot be empty",
    "deals_title_check": "title cannot be empty",
    "tasks_title_check": "title cannot be empty",
    "notes_body_check": "body cannot be empty",
}
