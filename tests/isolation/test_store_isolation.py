"""One tenant cannot see, change or detect another tenant's records."""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tenant_mcp.crm.store import TABLES
from tenant_mcp.db import Database
from tests.isolation.harness import (
    ENTITIES,
    MARK,
    TEXT_COLUMN,
    LeakError,
    Lines,
    Op,
    World,
    attempt,
    error_for,
    lines_up,
    ops,
)

HOLDING = [Lines(True, True), Lines(False, True), Lines(True, False)]


@pytest.mark.parametrize("lines", HOLDING, ids=str)
@settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(data=st.data())
async def test_random_operations_do_not_cross_tenants(
    lines: Lines, data: st.DataObject, world: World, app_db: Database, no_rls_db: Database
) -> None:
    """Holds with both lines up and with either one alone."""
    op = data.draw(ops(world))
    with lines_up(lines):
        await attempt(app_db if lines.rls else no_rls_db, world, op)


def _probes(world: World) -> list[Op]:
    """One aimed operation per kind and entity."""
    probes = []
    for entity in ENTITIES:
        victim = world.foreign[entity][0]
        column = TEXT_COLUMN[entity]
        probes += [
            Op("find", entity),
            Op("search", entity, query=MARK),
            Op("get", entity, (victim,)),
            Op("update", entity, (victim,), {column: "taken"}),
            Op("update_many", entity, (world.own[entity][0], victim), {column: "taken"}),
            Op("delete", entity, (victim,)),
        ]
    return probes


async def test_negative_control_without_both_lines_every_probe_leaks(
    world: World, no_rls_db: Database
) -> None:
    """If this test fails, the harness is blind and the tests above prove nothing."""
    with lines_up(Lines(code_filter=False, rls=False)):
        for op in _probes(world):
            with pytest.raises(LeakError):
                await attempt(no_rls_db, world, op)


@pytest.mark.parametrize("lines", HOLDING, ids=str)
async def test_aimed_probes_are_stopped(
    lines: Lines, world: World, app_db: Database, no_rls_db: Database
) -> None:
    with lines_up(lines):
        for op in _probes(world):
            await attempt(app_db if lines.rls else no_rls_db, world, op)


async def test_foreign_and_missing_records_get_the_same_answer(
    world: World, app_db: Database
) -> None:
    missing = 10**9
    for entity, table in TABLES.items():
        column = TEXT_COLUMN[entity]
        victim = world.foreign[entity][0]
        for kind in ("get", "update", "update_many", "delete"):
            answers = {
                await error_for(app_db, world.subject, Op(kind, entity, (i,), {column: "x"}))
                for i in (victim, missing)
            }
            assert answers == {f"not_found: {entity} <id> not found"}
        for ref, target in table.refs.items():
            answers = {
                await error_for(
                    app_db, world.subject, Op("create", entity, (), {column: "x", ref: i})
                )
                for i in (world.foreign[target][0], missing)
            }
            assert answers == {f"not_found: {target} <id> not found"}
