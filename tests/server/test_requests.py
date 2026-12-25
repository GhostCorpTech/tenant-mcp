"""Confirmations, repeated writes, audit log, rate limit, scopes."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from mcp import Client, MCPError
from mcp.types import CallToolResult, ElicitRequestParams, ElicitResult, InputRequiredResult

from tenant_mcp.db import Database
from tenant_mcp.server.app import REPLAYED_META_KEY, CrmServer, RateLimit
from tenant_mcp.server.requests import IDEMPOTENCY_META_KEY
from tests.conftest import SeededTenant
from tests.server.conftest import Caller, make_server

YES = ElicitResult(action="accept", content={"confirm": True})


async def rows(db: Database, tenant: SeededTenant, query: str) -> list[dict[str, Any]]:
    async with db.tenant(tenant.subject) as (conn, _):
        return await (await conn.execute(query)).fetchall()


async def audit(db: Database, tenant: SeededTenant) -> list[dict[str, Any]]:
    return await rows(db, tenant, "SELECT * FROM crm.audit_log ORDER BY id")


class Person:
    """Answers the server's questions and remembers them."""

    def __init__(self, answer: ElicitResult = YES) -> None:
        self.answer = answer
        self.questions: list[str] = []

    async def __call__(self, _: Any, params: ElicitRequestParams) -> ElicitResult:
        self.questions.append(params.message)
        return self.answer


async def call(
    server: CrmServer, person: Person | None, name: str, *, mode: Any = "auto", **arguments: Any
) -> CallToolResult:
    async with Client(server.mcp, elicitation_callback=person, mode=mode) as client:
        return await client.call_tool(name, arguments)


async def first_deal(tools: Caller, n: int = 0) -> dict[str, Any]:
    deals: list[dict[str, Any]] = (await tools.ok("search_deals"))["deals"]
    return deals[n]


# --- confirmations -------------------------------------------------------------------------------


async def test_delete_asks_and_names_what_will_be_lost(
    crm_server: CrmServer, tools: Caller
) -> None:
    person = Person()
    company = (await tools.ok("find_customer", query="Northwind Foods"))["companies"][0]
    answer = await call(crm_server, person, "delete_records", kind="company", ids=[company["id"]])
    assert answer.structured_content == {"deleted": 1}
    assert len(person.questions) == 1
    assert person.questions[0].startswith("Delete 1 company: “Northwind Foods”")
    assert "This also deletes 2 contacts, 2 deals" in person.questions[0]


@pytest.mark.parametrize(
    "answer",
    [
        ElicitResult(action="decline"),
        ElicitResult(action="cancel"),
        ElicitResult(action="accept", content={"confirm": False}),
        ElicitResult(action="accept", content={}),
    ],
)
async def test_anything_but_yes_changes_nothing(
    crm_server: CrmServer, tools: Caller, app_db: Database, acme: SeededTenant, answer: ElicitResult
) -> None:
    deal = await first_deal(tools)
    reply = await call(crm_server, Person(answer), "delete_records", kind="deal", ids=[deal["id"]])
    assert "declined" in reply.content[0].text  # type: ignore[union-attr]
    assert (await first_deal(tools))["id"] == deal["id"]
    assert [e["outcome"] for e in await audit(app_db, acme)][1:3] == [
        "confirmation_requested",
        "declined",
    ]


async def test_only_large_changes_need_consent(crm_server: CrmServer, tools: Caller) -> None:
    ids = [d["id"] for d in (await tools.ok("search_deals"))["deals"]]
    person = Person()
    await call(crm_server, person, "update_deals", deal_ids=ids[:5], stage="qualified")
    assert person.questions == []
    await call(crm_server, person, "update_deals", deal_ids=ids[:6], stage="lead")
    assert "Change 6 deals at once (stage = lead)" in person.questions[0]


async def ask(server: CrmServer, name: str, arguments: dict[str, Any]) -> InputRequiredResult:
    async with Client(server.mcp, elicitation_callback=Person()) as client:
        answer = await client.session.call_tool(name, arguments, allow_input_required=True)
    assert isinstance(answer, InputRequiredResult)
    return answer


async def reply(
    server: CrmServer, name: str, arguments: dict[str, Any], state: str | None
) -> CallToolResult | InputRequiredResult:
    async with Client(server.mcp, elicitation_callback=Person()) as client:
        return await client.session.call_tool(
            name,
            arguments,
            input_responses={"confirm": YES},
            request_state=state,
            allow_input_required=True,
        )


async def test_state_is_opaque_and_bound_to_the_arguments(
    crm_server: CrmServer, tools: Caller
) -> None:
    one, two = await first_deal(tools, 0), await first_deal(tools, 1)
    question = await ask(crm_server, "delete_records", {"kind": "deal", "ids": [one["id"]]})
    assert question.request_state is not None
    assert "nonce" not in question.request_state
    broken = question.request_state[:-2] + "xx"
    for ids, state in (([two["id"]], question.request_state), ([one["id"]], broken)):
        with pytest.raises(ExceptionGroup) as caught:
            await reply(crm_server, "delete_records", {"kind": "deal", "ids": ids}, state)
        assert caught.group_contains(MCPError, match="Invalid or expired requestState")
    assert (await first_deal(tools, 0))["id"] == one["id"]


async def test_another_replica_accepts_the_retry(
    crm_server: CrmServer, tools: Caller, app_db: Database, acme: SeededTenant
) -> None:
    deal = await first_deal(tools)
    arguments = {"kind": "deal", "ids": [deal["id"]]}
    question = await ask(crm_server, "delete_records", arguments)
    other = make_server(app_db, acme)
    answer = await reply(other, "delete_records", arguments, question.request_state)
    assert isinstance(answer, CallToolResult)
    assert answer.structured_content == {"deleted": 1}


async def test_one_consent_works_once_and_a_repeat_gets_the_same_answer(
    crm_server: CrmServer, tools: Caller, app_db: Database, acme: SeededTenant
) -> None:
    deal = await first_deal(tools)
    arguments = {"kind": "deal", "ids": [deal["id"]]}
    state = (await ask(crm_server, "delete_records", arguments)).request_state
    first = await reply(crm_server, "delete_records", arguments, state)
    again = await reply(crm_server, "delete_records", arguments, state)
    assert isinstance(first, CallToolResult)
    assert isinstance(again, CallToolResult)
    assert first.structured_content == again.structured_content == {"deleted": 1}
    assert (again.meta or {})[REPLAYED_META_KEY] is True
    assert [e["outcome"] for e in await audit(app_db, acme)][-2:] == ["ok", "replayed"]


async def test_a_changed_situation_is_asked_about_again(
    crm_server: CrmServer, tools: Caller
) -> None:
    deal = await first_deal(tools)
    arguments = {"kind": "deal", "ids": [deal["id"]]}
    question = await ask(crm_server, "delete_records", arguments)
    await tools.ok("create_tasks", title="Urgent call", deal_ids=[deal["id"]])
    answer = await reply(crm_server, "delete_records", arguments, question.request_state)
    assert isinstance(answer, InputRequiredResult)


async def test_consent_without_a_question_is_ignored(crm_server: CrmServer, tools: Caller) -> None:
    deal = await first_deal(tools)
    answer = await reply(
        crm_server, "delete_records", {"kind": "deal", "ids": [deal["id"]]}, state=None
    )
    assert isinstance(answer, InputRequiredResult)


async def test_client_that_cannot_ask_gets_a_protocol_error(
    crm_server: CrmServer, tools: Caller
) -> None:
    deal = await first_deal(tools)
    with pytest.raises(ExceptionGroup) as caught:
        await call(crm_server, None, "delete_records", kind="deal", ids=[deal["id"]])
    error = caught.value.exceptions[0]
    while isinstance(error, ExceptionGroup):
        error = error.exceptions[0]
    assert isinstance(error, MCPError)
    assert error.error.code == -32021
    assert error.error.data == {"requiredCapabilities": {"elicitation": {"form": {}}}}


async def test_a_question_nobody_could_be_asked_is_logged(
    crm_server: CrmServer, tools: Caller, app_db: Database, acme: SeededTenant
) -> None:
    deal = await first_deal(tools)
    arguments: dict[str, Any] = {"kind": "deal", "ids": [deal["id"]]}
    with pytest.raises(ExceptionGroup):
        await call(crm_server, None, "delete_records", **arguments)
    await call(crm_server, Person(), "delete_records", mode="legacy", **arguments)
    outcomes = [e["outcome"] for e in await audit(app_db, acme)]
    assert outcomes[-2:] == ["confirmation_unavailable"] * 2


async def test_old_protocol_reads_and_writes_but_cannot_delete(
    crm_server: CrmServer, tools: Caller
) -> None:
    deal = await first_deal(tools)
    old: dict[str, Any] = {"mode": "legacy"}
    ok = await call(crm_server, Person(), "update_deals", deal_ids=[deal["id"]], amount=5, **old)
    assert not ok.is_error
    refused = await call(
        crm_server, Person(), "delete_records", kind="deal", ids=[deal["id"]], **old
    )
    assert refused.is_error
    assert "Connect with MCP 2026-07-28" in refused.content[0].text  # type: ignore[union-attr]
    assert (await first_deal(tools))["id"] == deal["id"]


# --- repeated writes -----------------------------------------------------------------------------


async def keyed(server: CrmServer, key: str, name: str, **arguments: Any) -> CallToolResult:
    async with Client(server.mcp) as client:
        return await client.call_tool(name, arguments, meta={IDEMPOTENCY_META_KEY: key})


async def test_same_key_runs_once_even_when_repeated_concurrently(
    crm_server: CrmServer, app_db: Database, acme: SeededTenant
) -> None:
    answers = await asyncio.gather(
        *(keyed(crm_server, "k1", "save_customer", company={"name": "Once Ltd"}) for _ in range(5))
    )
    assert len({json.dumps(a.structured_content, sort_keys=True) for a in answers}) == 1
    found = await rows(app_db, acme, "SELECT id FROM crm.companies WHERE name = 'Once Ltd'")
    assert len(found) == 1


async def test_a_key_cannot_be_reused_for_another_request(crm_server: CrmServer) -> None:
    await keyed(crm_server, "k1", "save_customer", company={"name": "One"})
    answer = await keyed(crm_server, "k1", "save_customer", company={"name": "Two"})
    assert answer.is_error


async def test_failed_write_is_not_remembered(crm_server: CrmServer, tools: Caller) -> None:
    deal = await first_deal(tools)
    bad = await keyed(crm_server, "k", "create_tasks", title="t", deal_ids=[10**9])
    assert bad.is_error
    good = await keyed(crm_server, "k", "create_tasks", title="t", deal_ids=[deal["id"]])
    assert not good.is_error


async def test_identical_create_without_a_key_is_taken_for_a_repeat(
    tools: Caller, app_db: Database, acme: SeededTenant
) -> None:
    deal = await first_deal(tools)
    arguments = {"title": "Send samples", "deal_ids": [deal["id"]]}
    first = await tools.ok("create_tasks", **arguments)
    again = await tools.raw("create_tasks", **arguments)
    assert again.structured_content == first
    assert "nothing was created twice" in again.content[1].text  # type: ignore[union-attr]
    # Any change in between makes the same call a new wish.
    await tools.ok("update_tasks", task_ids=[first["created"][0]["id"]], done=True)
    assert await tools.ok("create_tasks", **arguments) != first
    found = await rows(app_db, acme, "SELECT id FROM crm.tasks WHERE title = 'Send samples'")
    assert len(found) == 2


async def test_repeated_update_is_applied_again(tools: Caller) -> None:
    """A -> B -> A must end at A: updates are never answered from memory without a key."""
    deal = await first_deal(tools)
    for stage in ("won", "lost", "won"):
        await tools.ok("update_deals", deal_ids=[deal["id"]], stage=stage)
    won = await tools.ok("search_deals", stages=["won"])
    assert deal["id"] in [d["id"] for d in won["deals"]]


# --- audit log -----------------------------------------------------------------------------------


async def test_audit_names_records_and_fields_but_never_values(
    tools: Caller, app_db: Database, acme: SeededTenant
) -> None:
    saved = await tools.ok(
        "save_customer",
        company={"name": "Secret GmbH"},
        contact={"first_name": "Greta", "phone": "+49 555"},
    )
    await tools.error("get_customer", company_id=10**9)
    await tools.error("save_customer", company={"Greta": "x"})
    await tools.ok("find_customer", query="Greta")
    entries = await audit(app_db, acme)
    assert [(e["tool"], e["outcome"]) for e in entries] == [
        ("save_customer", "ok"),
        ("get_customer", "not_found"),
        ("save_customer", "invalid_input"),
        ("find_customer", "ok"),
    ]
    assert entries[0]["details"] == {
        "fields": ["company.name", "contact.first_name", "contact.phone"]
    }
    assert entries[1]["details"] == {"ids": {"company_id": 10**9}}
    text = json.dumps(entries, default=str)
    assert saved["contact"]["first_name"] == "Greta"
    for value in ("Secret", "Greta", "+49"):
        assert value not in text
    assert entries[0]["client_id"] == "test-client"


async def test_the_trace_of_the_caller_reaches_the_audit_log(
    crm_server: CrmServer, app_db: Database, acme: SeededTenant
) -> None:
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    async with Client(crm_server.mcp) as client:
        parent = {"traceparent": f"00-{trace_id}-00f067aa0ba902b7-01"}
        await client.call_tool("search_deals", {}, meta=parent)
    assert (await audit(app_db, acme))[-1]["trace_id"] == trace_id


async def test_audit_log_is_append_only_for_the_server(
    tools: Caller, app_db: Database, acme: SeededTenant
) -> None:
    await tools.ok("search_deals")
    for statement in ("DELETE FROM crm.audit_log", "UPDATE crm.audit_log SET outcome = 'x'"):
        with pytest.raises(Exception, match="permission denied"):
            await rows(app_db, acme, statement)


# --- rate limit and scopes -----------------------------------------------------------------------


async def test_a_busy_tenant_is_slowed_down_and_others_are_not(
    app_db: Database, acme: SeededTenant, globex: SeededTenant
) -> None:
    limit = RateLimit(per_second=0.001, burst=3)
    # Two "replicas" share one bucket.
    busy = [Caller(make_server(app_db, acme, rate_limit=limit).mcp) for _ in range(2)]
    for i in range(3):
        await busy[i % 2].ok("search_deals")
    assert "too many requests" in await busy[1].error("search_deals")
    await Caller(make_server(app_db, globex, rate_limit=limit).mcp).ok("search_deals")
    assert (await audit(app_db, acme))[-1]["outcome"] == "rate_limited"


async def test_read_only_token_cannot_write(
    app_db: Database, acme: SeededTenant, tools: Caller
) -> None:
    deal = await first_deal(tools)
    reader = Caller(make_server(app_db, acme, scopes=frozenset({"crm:read"})).mcp)
    await reader.ok("search_deals")
    message = await reader.error("update_deals", deal_ids=[deal["id"]], amount=1)
    assert "needs the crm:write permission" in message
    assert (await audit(app_db, acme))[-1]["outcome"] == "insufficient_scope"


async def test_subject_without_a_company_gets_nothing(app_db: Database) -> None:
    nobody = SeededTenant(id=None, subject="stranger")  # type: ignore[arg-type]
    message = await Caller(make_server(app_db, nobody).mcp).error("search_deals")
    assert message == "this account has no active CRM company"
