"""The API-shaped tools: same capabilities as the task-shaped ones, one method each."""

from __future__ import annotations

import pytest

from tenant_mcp.db import Database
from tenant_mcp.server.toolset_api import API_DESCRIBED_TOOLSET, API_TOOLSET
from tests.conftest import SeededTenant
from tests.server.conftest import Caller, make_server


@pytest.fixture
def api(app_db: Database, acme: SeededTenant) -> Caller:
    return Caller(make_server(app_db, acme, toolset=API_TOOLSET).mcp)


def test_the_two_api_toolsets_differ_only_in_text() -> None:
    def shape(schema: object) -> object:
        if isinstance(schema, dict):
            return {
                k: shape(v)
                for k, v in schema.items()
                if not (k == "description" and isinstance(v, str))
            }
        return [shape(v) for v in schema] if isinstance(schema, list) else schema

    for plain, described in zip(API_TOOLSET.tools, API_DESCRIBED_TOOLSET.tools, strict=True):
        assert (plain.name, plain.run, plain.scope) == (
            described.name,
            described.run,
            described.scope,
        )
        assert shape(plain.definition().input_schema) == shape(described.definition().input_schema)
        assert "description" not in str(plain.definition().input_schema)
        assert len(plain.description) < len(described.description)


async def test_filters_ranges_and_sorting(api: Caller) -> None:
    page = await api.ok("list_deals", min_amount=20000, sort="-amount", limit=100)
    amounts = [deal["amount"] for deal in page["items"]]
    assert amounts == sorted(amounts, reverse=True)
    assert min(amounts) >= 20000
    assert page["total"] == len(amounts)
    overdue = await api.ok("list_tasks", done=False, due_to="2026-11-30", limit=100)
    assert overdue["total"] > 0
    assert all(t["due_date"] <= "2026-11-30" and not t["done"] for t in overdue["items"])


async def test_nested_lists_check_the_parent(api: Caller) -> None:
    company = (await api.ok("search_companies", query="Northwind Foods"))["items"][0]
    people = await api.ok("list_company_contacts", company_id=company["id"])
    assert people["total"] == 2
    assert await api.error("list_company_contacts", company_id=10**9) == (
        "company 1000000000 not found"
    )


async def test_writes(api: Caller) -> None:
    company = await api.ok("create_company", name="Zephyr Labs")
    deal = await api.ok("create_deal", company_id=company["id"], title="Pilot")
    assert (await api.ok("set_deal_stage", deal_id=deal["id"], stage="won"))["stage"] == "won"
    task = await api.ok("create_task", title="Call", deal_id=deal["id"])
    assert (await api.ok("complete_task", task_id=task["id"]))["done"] is True
    assert (await api.ok("reopen_task", task_id=task["id"]))["done"] is False
    changed = await api.ok("bulk_update_tasks", task_ids=[task["id"]], due_date="2027-01-01")
    assert changed["updated"][0]["due_date"] == "2027-01-01"
