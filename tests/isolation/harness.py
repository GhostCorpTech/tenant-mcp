"""Random CRM operations by one tenant, aimed at another tenant's records.

`Lines` says which lines of defence are up. The production code has no switch to turn them off:
the tests patch the filter out and connect as a role that bypasses row-level security.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

import pytest
from hypothesis import strategies as st
from psycopg import sql

from tenant_mcp.crm.errors import CrmError, NotFoundError
from tenant_mcp.crm.store import STAGES, TABLES, Crm, Entity
from tenant_mcp.db import Database

MARK = "[foreign]"
ENTITIES: tuple[Entity, ...] = tuple(TABLES)
TEXT_COLUMN: dict[Entity, str] = {
    "company": "name",
    "contact": "last_name",
    "deal": "title",
    "task": "title",
    "note": "body",
}


class LeakError(AssertionError):
    """An operation touched or revealed another tenant's record."""


@dataclass(frozen=True)
class Lines:
    code_filter: bool
    rls: bool

    def __str__(self) -> str:
        on = [name for name, up in (("filter", self.code_filter), ("rls", self.rls)) if up]
        return "+".join(on) or "none"


@contextmanager
def lines_up(lines: Lines) -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        if not lines.code_filter:
            patch.setattr(Crm, "_scope", lambda self, alias="t": sql.SQL("TRUE").format())
        yield


@dataclass(frozen=True)
class World:
    """Ids of both tenants, as the attacker might guess them."""

    subject: str
    own: dict[Entity, list[int]]
    foreign: dict[Entity, list[int]]


type Kind = Literal["find", "search", "get", "create", "update", "update_many", "delete"]
KINDS: tuple[Kind, ...] = ("find", "search", "get", "create", "update", "update_many", "delete")


@dataclass(frozen=True)
class Op:
    kind: Kind
    entity: Entity
    ids: tuple[int, ...] = ()
    fields: dict[str, Any] = field(default_factory=dict)
    query: str | None = None


def ops(world: World) -> st.SearchStrategy[Op]:
    def ids(entity: Entity) -> st.SearchStrategy[int]:
        return st.one_of(
            st.sampled_from(world.foreign[entity]),
            st.sampled_from(world.own[entity]),
            st.integers(min_value=10**9, max_value=10**9 + 50),
        )

    def fields(entity: Entity) -> st.SearchStrategy[dict[str, Any]]:
        choices: dict[str, st.SearchStrategy[Any]] = {
            column: ids(target) for column, target in TABLES[entity].refs.items()
        }
        choices[TEXT_COLUMN[entity]] = st.sampled_from(["x", "%", "o'brien; --"])
        if entity == "deal":
            choices["stage"] = st.sampled_from(STAGES)
            choices["amount"] = st.integers(min_value=0, max_value=10**6)
        return st.fixed_dictionaries({}, optional=choices)

    def build(entity: Entity) -> st.SearchStrategy[Op]:
        return st.builds(
            Op,
            kind=st.sampled_from(KINDS),
            entity=st.just(entity),
            ids=st.lists(ids(entity), min_size=1, max_size=3).map(tuple),
            fields=fields(entity),
            query=st.sampled_from([MARK, "foreign", "a", "%", "_", "\\", "' OR 1=1 --"]),
        )

    return st.sampled_from(ENTITIES).flatmap(build)


async def _apply(crm: Crm, op: Op) -> Any:
    match op.kind:
        case "find":
            refs = {k: v for k, v in op.fields.items() if k in TABLES[op.entity].refs}
            page = await crm.find(op.entity, filters=refs, limit=100)
            return page.items
        case "search":
            page = await crm.find(op.entity, query=op.query, limit=100)
            return page.items
        case "get":
            return [await crm.get(op.entity, op.ids[0])]
        case "create":
            return [await crm.create(op.entity, op.fields)]
        case "update":
            return [await crm.update(op.entity, op.ids[0], op.fields)]
        case "update_many":
            return await crm.update_many(op.entity, op.ids, op.fields)
        case "delete":
            await crm.delete(op.entity, op.ids)
            return []


async def attempt(db: Database, world: World, op: Op) -> None:
    """Run one operation, roll it back, and raise LeakError if it crossed the boundary."""
    async with db.tenant(world.subject) as (conn, tenant), conn.transaction(force_rollback=True):
        try:
            records = await _apply(Crm(conn, tenant), op)
        except CrmError as exc:
            if MARK in str(exc):
                raise LeakError(f"error text of {op} reveals foreign data: {exc}") from exc
            return
    # Any record that is not the caller's own counts, whoever it belongs to: the marked tenant is
    # not the only other one in the database.
    if op.kind != "create" and {r["id"] for r in records} - set(world.own[op.entity]):
        raise LeakError(f"{op} returned a foreign record")
    if MARK in json.dumps(records):
        raise LeakError(f"{op} returned foreign text")
    if op.kind in ("get", "update", "update_many", "delete"):
        used = op.ids if op.kind in ("update_many", "delete") else op.ids[:1]
        if set(used) & set(world.foreign[op.entity]):
            raise LeakError(f"{op} accepted a foreign id")
    if op.kind in ("create", "update", "update_many"):
        for column, target in TABLES[op.entity].refs.items():
            if op.fields.get(column) in world.foreign[target]:
                raise LeakError(f"{op} linked to a foreign record")


async def error_for(db: Database, subject: str, op: Op) -> str:
    async with db.tenant(subject) as (conn, tenant), conn.transaction(force_rollback=True):
        try:
            await _apply(Crm(conn, tenant), op)
        except NotFoundError as exc:
            return f"{exc.code}: {exc}".replace(str(exc.record_id), "<id>")
    return "no error"
