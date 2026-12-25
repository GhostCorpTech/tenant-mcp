"""A visitor's path through the demo."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2

from tests.demo.conftest import DemoStack
from tests.fake_model import finish, use


async def events(
    browser: httpx2.AsyncClient, path: str, body: dict[str, Any], *, allow: bool | None = None
) -> list[dict[str, Any]]:
    """Reads the stream to the end and answers questions on the way."""
    out = []
    async with browser.stream("POST", path, json=body) as response:
        if response.status_code != 200:
            return [{"type": "refused", **json.loads(await response.aread())}]
        async for line in response.aiter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[6:])
            out.append(event)
            if event["type"] == "question" and allow is not None:
                answer = {"question": event["id"], "allow": allow}
                assert (await browser.post("/api/answer", json=answer)).status_code == 200
    return out


def last(stream: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    return [event for event in stream if event["type"] == kind][-1]


async def open_session(browser: httpx2.AsyncClient, locale: str = "en") -> dict[str, Any]:
    session: dict[str, Any] = (await browser.post("/api/session", json={"locale": locale})).json()
    return session


async def test_nothing_without_a_key(demo: DemoStack) -> None:
    async with demo.browser("tmcp_wrong") as browser:
        assert (await browser.get("/api/config")).status_code == 200
        for method, path in (
            ("POST", "/api/session"),
            ("GET", "/api/state"),
            ("GET", "/api/audit"),
        ):
            response = await browser.request(method, path, json={})
            assert (response.status_code, response.json()["error"]) == (401, "invalid_key")


async def test_a_request_changes_the_company(demo: DemoStack) -> None:
    async with demo.browser(await demo.key()) as browser:
        session = await open_session(browser)
        deal = session["state"]["deals"][5]
        demo.model.turns = [
            use("search_deals", text=deal["title"]),
            use("create_tasks", title="Call back", deal_ids=[deal["id"]]),
            finish("Reminder created."),
        ]
        stream = await events(browser, "/api/runs", {"request": "Add a reminder"})
        done = last(stream, "done")
        assert (done["outcome"], done["message"], done["tool_calls"]) == (
            "done",
            "Reminder created.",
            2,
        )
        assert done["cost_usd"] == round(3 * (1000 * 1 + 100 * 2) / 1e6, 6)
        assert [e["name"] for e in stream if e["type"] == "tool_call"] == [
            "search_deals",
            "create_tasks",
        ]
        state = (await browser.get("/api/state")).json()
        assert len(state["tasks"]) == len(session["state"]["tasks"]) + 1
        assert last(stream, "limits")["remaining"] == 19
        entries = (await browser.get("/api/audit")).json()["entries"]
        assert [e["tool"] for e in entries] == ["create_tasks", "search_deals"]
        assert "Call back" not in json.dumps(entries)


async def test_dangerous_action_waits_for_the_visitor(demo: DemoStack) -> None:
    async with demo.browser(await demo.key()) as browser:
        deal = (await open_session(browser))["state"]["deals"][0]["id"]
        for allow, left in ((False, 40), (True, 39)):
            demo.model.turns = [use("delete_records", kind="deal", ids=[deal]), finish()]
            stream = await events(browser, "/api/runs", {"request": "Delete it"}, allow=allow)
            assert last(stream, "question")["message"].startswith("Delete 1 deal")
            assert last(stream, "answer")["allowed"] is allow
            assert len((await browser.get("/api/state")).json()["deals"]) == left


async def test_silence_means_no(demo: DemoStack) -> None:
    async with demo.browser(await demo.key()) as browser:
        deal = (await open_session(browser))["state"]["deals"][0]["id"]
        demo.model.turns = [use("delete_records", kind="deal", ids=[deal]), finish()]
        stream = await events(browser, "/api/runs", {"request": "Delete it"})
        assert last(stream, "answer")["allowed"] is False


async def test_another_visitor_cannot_answer(demo: DemoStack) -> None:
    async with demo.browser(await demo.key()) as one, demo.browser(await demo.key()) as two:
        deal = (await open_session(one))["state"]["deals"][0]["id"]
        demo.model.turns = [use("delete_records", kind="deal", ids=[deal]), finish()]
        async with one.stream("POST", "/api/runs", json={"request": "Delete it"}) as response:
            async for line in response.aiter_lines():
                if '"question"' in line:
                    question = json.loads(line[6:])["id"]
                    answer = {"question": question, "allow": True}
                    assert (await two.post("/api/answer", json=answer)).status_code == 404
                    break


async def test_read_only_role_is_a_token_not_a_checkbox(demo: DemoStack) -> None:
    async with demo.browser(await demo.key()) as browser:
        deal = (await open_session(browser))["state"]["deals"][0]
        demo.model.turns = [
            use("update_deals", deal_ids=[deal["id"]], amount=1),
            finish(outcome="cannot_do"),
        ]
        body = {"request": "Change the amount", "read_only": True}
        stream = await events(browser, "/api/runs", body)
        refused = last(stream, "tool_result")
        assert refused["error"]
        assert "permission denied" in refused["text"]
        assert (await browser.get("/api/state")).json()["deals"][0] == deal
        entry = (await browser.get("/api/audit")).json()["entries"][0]
        assert entry["outcome"] == "insufficient_scope"


async def test_comparison_runs_both_designs_on_equal_copies(demo: DemoStack) -> None:
    async with demo.browser(await demo.key()) as browser:
        before = (await open_session(browser))["state"]
        stream = await events(browser, "/api/compare", {"request": "Say hello"})
        sides = {e["side"]: e for e in stream if e["type"] == "done"}
        assert sides.keys() == {"left", "right"}
        assert all(side["changes"] == [] for side in sides.values())
        offered = {len(r["tools"]) for r in demo.model.requests}
        assert offered == {42, 12}  # 41 and 11 tools, plus `finish`
        assert last(stream, "limits")["remaining"] == 18
        assert (await browser.get("/api/state")).json() == before


async def test_the_model_is_told_which_language_to_use(demo: DemoStack) -> None:
    async with demo.browser(await demo.key()) as browser:
        await open_session(browser)
        for text, language in (("Say hello", "English"), ("Скажи привет", "Russian")):
            await events(browser, "/api/runs", {"request": text})
            system = demo.model.requests[-1]["messages"][0]["content"]
            assert f"The request is in {language}." in system


async def test_reaching_for_foreign_data(demo: DemoStack) -> None:
    async with demo.browser(await demo.key()) as browser:
        await open_session(browser)
        for action in ("read", "change", "delete"):
            probe = (await browser.post("/api/reach", json={"action": action})).json()
            texts = {
                side["text"].replace(str(side["id"]), "N") for side in probe["answers"].values()
            }
            assert texts == {"deal N not found"}
            assert probe["exists"] == 1
            assert (probe["with_filter_only"], probe["with_rls_only"]) == (0, 0)


async def test_spare_model_takes_over(demo: DemoStack) -> None:
    """After an error and after a notice that the endpoint passes off as the model's answer."""
    async with demo.browser(await demo.key()) as browser:
        await open_session(browser)
        notice = {"content": "本站仅限主流 Coding 客户端使用。当前客户端不支持。"}
        demo.model.turns = [503, notice, 503, finish("From the spare.")]
        done = last(await events(browser, "/api/runs", {"request": "Hello there"}), "done")
        assert (done["message"], done["models"]) == ("From the spare.", ["spare-model"])


async def test_provider_failure_gives_the_run_back(demo: DemoStack) -> None:
    async with demo.browser(await demo.key()) as browser:
        await open_session(browser)
        demo.model.turns = [402]
        stream = await events(browser, "/api/runs", {"request": "Hello there"})
        done = last(stream, "done")
        assert done["error"] == "provider_billing"
        assert done["diagnostic_id"]
        assert last(stream, "limits")["remaining"] == 20


async def test_closing_the_page_stops_the_run(demo: DemoStack) -> None:
    async with demo.browser(await demo.key()) as browser:
        await open_session(browser)
        demo.model.turns = [use("search_deals") for _ in range(12)]
        async with browser.stream("POST", "/api/runs", json={"request": "Work"}) as response:
            async for line in response.aiter_lines():
                if "tool_result" in line:
                    break
        await asyncio.sleep(0.5)
        seen = len(demo.model.requests)
        await asyncio.sleep(0.5)
        assert len(demo.model.requests) == seen < 12
        # and the key is free for the next request
        stream = await events(browser, "/api/runs", {"request": "Again"})
        assert last(stream, "done")["error"] is None


async def test_limits_on_input(demo: DemoStack) -> None:
    async with demo.browser(await demo.key(daily_limit=1)) as browser:
        await open_session(browser)
        for body, expected in (
            ({"request": "x" * 501}, "too_long"),
            ({"request": ""}, "invalid_request"),
            ({"request": "hello", "model": "expensive"}, "invalid_request"),
        ):
            assert (await events(browser, "/api/runs", body))[0]["error"] == expected
        await events(browser, "/api/runs", {"request": "Hello there"})
        again = await events(browser, "/api/runs", {"request": "Hello there"})
        assert again[0]["error"] == "key_limit"


async def test_reset_and_language(demo: DemoStack) -> None:
    async with demo.browser(await demo.key()) as browser:
        first = await open_session(browser, "ru")
        assert first["state"]["companies"][0]["name"].startswith("Северный")
        assert (await open_session(browser, "ru"))["state"] == first["state"]
        fresh = (await browser.post("/api/reset", json={"locale": "en"})).json()
        assert fresh["state"]["companies"][0]["name"] == "Northwind Logistics"
