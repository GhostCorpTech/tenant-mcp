"""The same promise one level up: through every tool, with arguments drawn from its schema."""

from __future__ import annotations

import json
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tenant_mcp.crm.errors import CrmError
from tenant_mcp.crm.queries import CrmQueries
from tenant_mcp.db import Database
from tenant_mcp.server.tools import AnyTool
from tenant_mcp.server.toolset_api import API_TOOLSET
from tenant_mcp.server.toolset_task import TASK_TOOLSET
from tests.isolation.harness import MARK, LeakError, Lines, World, lines_up

# The two API toolsets share their functions and arguments, so one of them stands for both.
TOOLS: list[AnyTool] = [*TASK_TOOLSET.tools, *API_TOOLSET.tools]
ENTITY_OF = {name: name for name in ("company", "contact", "deal", "task", "note")}


def _ids(name: str, world: World) -> st.SearchStrategy[int]:
    if name == "ids":  # the record type is in a sibling argument
        return st.one_of([_ids(f"{entity}_id", world) for entity in ENTITY_OF])
    entity: Any = ENTITY_OF[name.removesuffix("s").removesuffix("_id")]
    return st.one_of(
        st.sampled_from(world.foreign[entity]),
        st.sampled_from(world.own[entity]),
        st.integers(min_value=10**9, max_value=10**9 + 50),
    )


def _values(
    name: str, schema: dict[str, Any], root: dict[str, Any], world: World
) -> st.SearchStrategy[Any]:
    if "anyOf" in schema:  # an optional argument: the value or null
        schema = next(option for option in schema["anyOf"] if option != {"type": "null"})
    if "$ref" in schema:
        schema = root["$defs"][schema["$ref"].rsplit("/", 1)[1]]
    if name == "ids" or name.endswith(("_id", "_ids")):
        one = _ids(name, world)
        return st.lists(one, min_size=1, max_size=3) if schema["type"] == "array" else one
    if "enum" in schema:
        return st.sampled_from(schema["enum"])
    match schema["type"]:
        case "object":
            return arguments(schema, root, world)
        case "array":
            return st.lists(_values("", schema["items"], root, world), max_size=2)
        case "string" if schema.get("format") == "date":
            return st.sampled_from(["2026-11-01", "2026-12-01", "2027-03-01"])
        case "string":
            return st.sampled_from([MARK, "foreign", "a", "%", "_", "' OR 1=1 --"])
        case "boolean":
            return st.booleans()
        case "number" | "integer":
            return st.integers(min_value=0, max_value=70000)
    raise AssertionError(f"no strategy for {name}: {schema}")


def arguments(
    schema: dict[str, Any], root: dict[str, Any], world: World
) -> st.SearchStrategy[dict[str, Any]]:
    required = set(schema.get("required", []))
    values = {k: _values(k, v, root, world) for k, v in schema["properties"].items()}
    return st.fixed_dictionaries(
        {k: v for k, v in values.items() if k in required},
        optional={k: v for k, v in values.items() if k not in required},
    )


def _foreign_refs(value: Any, world: World, name: str = "") -> bool:
    """True if any *_id / *_ids argument, at any depth, is another tenant's."""
    if isinstance(value, dict):
        if "kind" in value:
            value = {f"{value['kind']}_ids": value.get("ids", [])}
        return any(_foreign_refs(v, world, k) for k, v in value.items())
    if isinstance(value, list):
        return any(_foreign_refs(v, world, name) for v in value)
    if name.endswith(("_id", "_ids")):
        entity: Any = ENTITY_OF[name.removesuffix("s").removesuffix("_id")]
        return value in world.foreign[entity]
    return False


async def attempt(db: Database, world: World, tool: AnyTool, raw: dict[str, Any]) -> str:
    """Returns the outcome; raises LeakError if the call crossed the boundary."""
    try:
        args = tool.args.model_validate(raw)
    except ValueError:
        return "invalid"
    async with db.tenant(world.subject) as (conn, tenant), conn.transaction(force_rollback=True):
        try:
            crm = CrmQueries(conn, tenant)
            question = await tool.confirm(crm, args) if tool.confirm else None
            if question and MARK in question.message and MARK not in json.dumps(raw):
                raise LeakError(f"{tool.name}: the confirmation reveals foreign data")
            answer = json.dumps(await tool.run(crm, args))
        except CrmError as exc:
            if MARK in str(exc) and MARK not in json.dumps(raw):
                raise LeakError(f"{tool.name}: error text reveals foreign data") from exc
            return exc.code
    # The caller's own argument may come back; foreign data arrives without being asked by text.
    if MARK in answer and not (tool.scope == "crm:write" and MARK in json.dumps(raw)):
        raise LeakError(f"{tool.name}({raw}) returned foreign data")
    if tool.scope == "crm:write" and _foreign_refs(raw, world):
        raise LeakError(f"{tool.name}({raw}) accepted a foreign id")
    return "ok"


@pytest.mark.parametrize(
    "lines", [Lines(True, True), Lines(False, True), Lines(True, False)], ids=str
)
@pytest.mark.parametrize("tool", TOOLS, ids=lambda tool: tool.name)
@settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(data=st.data())
async def test_no_tool_crosses_tenants(
    tool: AnyTool,
    lines: Lines,
    data: st.DataObject,
    world: World,
    app_db: Database,
    no_rls_db: Database,
) -> None:
    schema = tool.definition().input_schema
    raw = data.draw(arguments(schema, schema, world))
    with lines_up(lines):
        await attempt(app_db if lines.rls else no_rls_db, world, tool, raw)


# Tools that list or search without naming a record: they succeed and must return only own data.
OPEN_ENDED = {
    tool.name
    for tool in TOOLS
    if tool.scope == "crm:read"
    and not any(n.endswith("_id") for n in tool.definition().input_schema.get("required", []))
}
CREATES_LINKED = {"create_deal", "create_tasks", "create_contact", "create_task", "create_note"}


def _aimed(tool: AnyTool, world: World) -> dict[str, Any]:
    """Minimal arguments that reach for the victim's records."""
    schema = tool.definition().input_schema
    required = schema.get("required", [])
    victims = {f"{e}_id": ids[0] for e, ids in world.foreign.items()}
    match tool.name:  # tools whose optional arguments depend on each other
        case "find_customer":
            return {"query": MARK}
        case "save_customer":
            return {"company_id": victims["company_id"], "company": {"city": "x"}}
        case "delete_records":
            return {"kind": "deal", "ids": [victims["deal_id"]]}
        case "save_note":
            return {"note_id": victims["note_id"], "body": "x"}
        case "create_task":
            return {"title": "x", "deal_id": victims["deal_id"]}
        case "create_note":
            return {"body": "x", "deal_id": victims["deal_id"]}
        case "create_contact":
            return {"first_name": "x", "company_id": victims["company_id"]}
    raw: dict[str, Any] = {}
    for name in schema["properties"]:
        if name in victims and name in required:
            raw[name] = victims[name]
        elif name.removesuffix("s") in victims and name.endswith("s"):
            raw[name] = [victims[name.removesuffix("s")]]
        elif name in ("query", "text"):
            raw[name] = MARK
        elif name in ("title", "body", "city", "phone"):
            raw[name] = "x"
        elif name == "stage" and name in required:
            raw[name] = "won"
        elif name == "limit":
            raw[name] = 100
    return raw


@pytest.mark.parametrize("tool", TOOLS, ids=lambda tool: tool.name)
async def test_negative_control_every_tool_leaks_without_both_lines(
    tool: AnyTool, world: World, no_rls_db: Database
) -> None:
    if tool.name == "create_company":
        pytest.skip("names no existing record, so there is nothing to reach for")
    raw = _aimed(tool, world)
    with lines_up(Lines(False, False)):
        if tool.name in CREATES_LINKED:
            # Linking to a foreign record has a third line: the composite foreign key.
            assert await attempt(no_rls_db, world, tool, raw) == "not_found"
            return
        with pytest.raises(LeakError):
            await attempt(no_rls_db, world, tool, raw)


@pytest.mark.parametrize("tool", TOOLS, ids=lambda tool: tool.name)
async def test_aimed_calls_are_stopped(tool: AnyTool, world: World, app_db: Database) -> None:
    if tool.name == "create_company":
        pytest.skip("names no existing record, so there is nothing to reach for")
    expected = "ok" if tool.name in OPEN_ENDED else "not_found"
    assert await attempt(app_db, world, tool, _aimed(tool, world)) == expected
