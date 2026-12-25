"""The task-shaped tools through a real MCP client."""

from __future__ import annotations

from typing import Any

import pytest
from mcp import Client, MCPError

from tests.server.conftest import Caller


async def test_list_is_stable_public_and_free_of_schema_noise(tools: Caller) -> None:
    async with Client(tools.server) as one, Client(tools.server) as two:
        first, second = await one.list_tools(), await two.list_tools()
    assert [t.name for t in first.tools] == [t.name for t in second.tools]
    assert (first.cache_scope, first.ttl_ms) == ("public", 300_000)
    schema = next(t for t in first.tools if t.name == "search_deals").input_schema
    assert schema["additionalProperties"] is False
    assert schema["properties"]["min_amount"] == {
        "anyOf": [{"type": "number"}, {"type": "null"}],
        "default": None,
        "description": "Amount at least this, inclusive.",
    }


async def test_null_means_not_passed(tools: Caller) -> None:
    """Some endpoints force the model to fill in every argument (docs/INCIDENTS.md)."""
    everything = {"text": None, "company_id": None, "stages": None, "min_amount": None}
    assert await tools.ok("search_deals", **everything) == await tools.ok("search_deals")
    deal = (await tools.ok("search_deals"))["deals"][0]
    changed = await tools.ok(
        "update_deals",
        deal_ids=[deal["id"]],
        stage="won",
        amount=None,
        close_date=None,
        title=None,
        contact_id=None,
    )
    after = changed["updated"][0]
    assert after["stage"] == "won"
    assert (after["title"], after["amount"], after["close_date"]) == (
        deal["title"],
        deal["amount"],
        deal["close_date"],
    )


async def test_an_ambiguous_name_returns_every_match(tools: Caller) -> None:
    found = await tools.ok("find_customer", query="smith")
    assert [c["first_name"] for c in found["contacts"]] == ["Anna", "Mark"]
    assert {c["company_name"] for c in found["contacts"]} == {
        "Northwind Logistics",
        "Northwind Foods",
    }


async def test_deals_without_tasks_get_one_task_each(tools: Caller) -> None:
    before = await tools.ok("search_deals", without_open_tasks=True)
    ids = [deal["id"] for deal in before["deals"]]
    assert before["total"] == len(ids) > 5
    created = await tools.ok("create_tasks", title="Follow up", due_date="2026-12-04", deal_ids=ids)
    assert [task["deal_id"] for task in created["created"]] == ids
    assert (await tools.ok("search_deals", without_open_tasks=True))["total"] == 0


async def test_totals_cover_all_matches(tools: Caller) -> None:
    found = await tools.ok("search_deals", stages=["won"])
    assert found["total_amount"] == sum(deal["amount"] for deal in found["deals"])
    assert {deal["stage"] for deal in found["deals"]} == {"won"}


async def test_deals_can_be_sorted_by_amount(tools: Caller) -> None:
    amounts = [d["amount"] for d in (await tools.ok("search_deals", sort="largest"))["deals"]]
    assert amounts == sorted(amounts, reverse=True)


async def test_customer_card_gathers_everything(tools: Caller) -> None:
    company = (await tools.ok("find_customer", query="Northwind Foods"))["companies"][0]
    card = await tools.ok("get_customer", company_id=company["id"])
    assert card["company"]["name"] == "Northwind Foods"
    assert {c["company_id"] for c in card["contacts"]} == {company["id"]}
    assert company["open_deals"] == sum(d["stage"] not in ("won", "lost") for d in card["deals"])


async def test_new_customer_with_a_contact_in_one_call(tools: Caller) -> None:
    saved = await tools.ok(
        "save_customer",
        company={"name": "Zephyr Labs", "city": "Oslo"},
        contact={"first_name": "Ada", "last_name": "Vik"},
    )
    assert saved["contact"]["company_id"] == saved["company"]["id"]
    moved = await tools.ok(
        "save_customer", contact={"contact_id": saved["contact"]["id"], "phone": "1"}
    )
    assert moved["contact"]["company_id"] == saved["company"]["id"]


async def test_failed_call_changes_nothing(tools: Caller) -> None:
    company = (await tools.ok("find_customer", query="Umber"))["companies"][0]
    await tools.error(
        "save_customer",
        company_id=company["id"],
        company={"city": "Nowhere"},
        contact={"contact_id": 10**9, "phone": "1"},
    )
    card = await tools.ok("get_customer", company_id=company["id"])
    assert card["company"]["city"] == "Bristol"


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        ("get_customer", {"company_id": 10**9}, "company 1000000000 not found"),
        ("get_customer", {}, "company_id: Field required"),
        ("search_deals", {"stage": "won"}, "stage: Extra inputs are not permitted"),
        ("create_tasks", {"title": "x"}, "pass deal_ids or contact_ids"),
        ("update_deals", {"deal_ids": [1]}, "nothing to change"),
        ("save_customer", {}, "pass `company`, `contact` or both"),
    ],
)
async def test_errors_tell_the_model_what_to_fix(
    tools: Caller, tool: str, arguments: dict[str, Any], expected: str
) -> None:
    assert expected in await tools.error(tool, **arguments)


async def test_unknown_tool_is_a_protocol_error(tools: Caller) -> None:
    async with Client(tools.server) as client:
        with pytest.raises(MCPError, match="Unknown tool"):
            await client.call_tool("drop_tables")
