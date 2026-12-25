"""Which calls need a person's consent, and what exactly the person is asked."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from tenant_mcp.crm.queries import CrmQueries
from tenant_mcp.crm.store import Entity, Record
from tenant_mcp.server.tools import Confirmation

# Changing up to this many records at once is ordinary work.
BULK_LIMIT = 5
_SHOWN = 5
_PLURAL = {
    "company": "companies",
    "contact": "contacts",
    "deal": "deals",
    "task": "tasks",
    "note": "notes",
}


def _label(entity: Entity, record: Record) -> str:
    match entity:
        case "company":
            return str(record["name"])
        case "contact":
            return f"{record['first_name']} {record['last_name']}".strip()
        case "note":
            body = str(record["body"])
            return body if len(body) <= 40 else body[:39] + "…"
        case _:
            return str(record["title"])


def _names(entity: Entity, records: Sequence[Record]) -> str:
    shown = ", ".join(f"“{_label(entity, r)}” (#{r['id']})" for r in records[:_SHOWN])
    rest = len(records) - _SHOWN
    return f"{shown} and {rest} more" if rest > 0 else shown


def _count(entity: str, n: int) -> str:
    return f"{n} {entity if n == 1 else _PLURAL[entity]}"


async def confirm_delete(crm: CrmQueries, entity: Entity, ids: Sequence[int]) -> Confirmation:
    records = await crm.get_many(entity, ids)
    message = f"Delete {_count(entity, len(records))}: {_names(entity, records)}?"
    dependents = await crm.dependents(entity, ids)
    lost = [_count(kind, n) for kind, n in dependents.items() if n]
    if lost:
        message += f" This also deletes {', '.join(lost)}."
    return Confirmation(
        message + " This cannot be undone.",
        {"ids": [r["id"] for r in records], "dependents": dependents},
    )


async def confirm_bulk_change(
    crm: CrmQueries, entity: Entity, ids: Sequence[int], fields: Mapping[str, Any]
) -> Confirmation | None:
    if len(set(ids)) <= BULK_LIMIT:
        return None
    records = await crm.get_many(entity, ids)
    changes = ", ".join(f"{name} = {value}" for name, value in fields.items())
    return Confirmation(
        f"Change {_count(entity, len(records))} at once ({changes}): {_names(entity, records)}?",
        {"ids": [r["id"] for r in records]},
    )
