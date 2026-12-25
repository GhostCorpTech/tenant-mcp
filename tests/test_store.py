"""CRM behaviour inside one tenant."""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator

import pytest

from tenant_mcp import provision
from tenant_mcp.crm.errors import InvalidInputError, NotFoundError
from tenant_mcp.crm.store import Crm
from tenant_mcp.db import Database, UnknownSubjectError
from tests.conftest import TODAY, SeededTenant


@pytest.fixture
async def crm(app_db: Database, acme: SeededTenant) -> AsyncIterator[Crm]:
    async with app_db.tenant(acme.subject) as (conn, tenant):
        yield Crm(conn, tenant)


async def test_search_matches_every_word(crm: Crm) -> None:
    page = await crm.find("contact", query="anna smith")
    assert [(c["first_name"], c["last_name"]) for c in page.items] == [("Anna", "Smith")]
    assert (await crm.find("contact", query="smith")).total == 2


async def test_like_wildcards_are_literal(crm: Crm) -> None:
    assert (await crm.find("company", query="%")).total == 0
    assert (await crm.find("company", query="_")).total == 0


async def test_pages_report_the_total(crm: Crm) -> None:
    page = await crm.find("deal", limit=15, offset=30)
    assert (len(page.items), page.total) == (10, 40)


async def test_records_are_json_ready_and_hide_the_tenant(crm: Crm) -> None:
    deal = (await crm.find("deal", limit=1)).items[0]
    assert "tenant_id" not in deal
    assert isinstance(deal["amount"], int)
    assert dt.date.fromisoformat(deal["close_date"])


async def test_create_update_delete(crm: Crm) -> None:
    company = await crm.create("company", {"name": "New Co", "city": None})
    deal = await crm.create("deal", {"company_id": company["id"], "title": "First"})
    assert deal["stage"] == "lead"
    deal = await crm.update("deal", deal["id"], {"stage": "won", "amount": 10.5})
    assert (deal["stage"], deal["amount"]) == ("won", 10.5)
    await crm.create("task", {"deal_id": deal["id"], "title": "t"})
    assert await crm.delete("company", [company["id"]]) == 1
    with pytest.raises(NotFoundError):
        await crm.get("deal", deal["id"])


async def test_update_many_is_all_or_nothing(crm: Crm) -> None:
    ids = [d["id"] for d in (await crm.find("deal", limit=3)).items]
    with pytest.raises(NotFoundError):
        await crm.update_many("deal", [*ids, 10**9], {"amount": 1})
    assert all(deal["amount"] != 1 for deal in await crm.get_many("deal", ids))


@pytest.mark.parametrize(
    ("entity", "fields", "message"),
    [
        ("deal", {"title": "x"}, "company_id is required"),
        ("company", {"name": ""}, "name cannot be empty"),
        ("company", {"nope": 1}, "unknown field"),
        ("note", {"body": "x"}, "exactly one of"),
        ("company", {}, "name is required"),
    ],
)
async def test_invalid_input_is_explained(
    crm: Crm, entity: str, fields: dict[str, object], message: str
) -> None:
    with pytest.raises(InvalidInputError, match=message):
        await crm.create(entity, fields)  # type: ignore[arg-type]


async def test_invalid_stage_does_not_break_the_transaction(crm: Crm) -> None:
    deal = (await crm.find("deal", limit=1)).items[0]
    with pytest.raises(InvalidInputError):
        await crm.update("deal", deal["id"], {"stage": "bogus"})
    assert await crm.get("deal", deal["id"]) == deal


async def test_today_follows_the_frozen_date(crm: Crm) -> None:
    assert crm.today == TODAY


async def test_access_ends_with_the_membership_or_the_tenant(
    app_db: Database, admin_db: Database, acme: SeededTenant, globex: SeededTenant
) -> None:
    async with admin_db.connection() as conn:
        await conn.execute("DELETE FROM crm.members WHERE subject = %s", (acme.subject,))
        await conn.execute(
            "UPDATE crm.tenants SET expires_at = now() - interval '1 second' WHERE id = %s",
            (globex.id,),
        )
    for subject in (acme.subject, globex.subject):
        with pytest.raises(UnknownSubjectError):
            async with app_db.tenant(subject):
                pass


async def test_deleting_a_tenant_removes_its_records(
    admin_db: Database, acme: SeededTenant
) -> None:
    async with admin_db.connection() as conn:
        await provision.delete_tenant(conn, acme.id)
        cur = await conn.execute(
            "SELECT count(*) AS n FROM crm.companies WHERE tenant_id = %s", (acme.id,)
        )
        assert await cur.fetchone() == {"n": 0}
