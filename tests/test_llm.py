"""The model client against a scripted endpoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from starlette.applications import Starlette
from starlette.routing import Route

from tenant_mcp.agent.llm import NOTICES, Llm, LlmChain, LlmSettings, Price, ProviderError, Usage
from tests.fake_model import Model, use
from tests.http.conftest import free_port, serve


@dataclass
class Endpoint:
    url: str
    model: Model

    def llm(self, name: str = "m", retries: int = 1) -> Llm:
        return Llm(LlmSettings(self.url, name, "secret-key", retries=retries))


@pytest.fixture(scope="module")
async def running() -> AsyncIterator[Endpoint]:
    model, port = Model(), free_port()
    app = Starlette(routes=[Route("/v1/chat/completions", model.complete, methods=["POST"])])
    async with serve(app, port):
        yield Endpoint(f"http://127.0.0.1:{port}/v1", model)


@pytest.fixture
def endpoint(running: Endpoint) -> Endpoint:
    running.model.turns.clear()
    running.model.requests.clear()
    return running


async def test_tool_calls_and_usage(endpoint: Endpoint) -> None:
    endpoint.model.turns = [use("search_deals", text="x")]
    done = await endpoint.llm().complete([], [])
    assert (done.tool_calls[0].name, done.tool_calls[0].arguments) == (
        "search_deals",
        '{"text": "x"}',
    )
    assert (done.usage.input, done.usage.output, done.model) == (1000, 100, "m")


async def test_a_notice_from_the_endpoint_is_not_the_models_answer(endpoint: Endpoint) -> None:
    notice = {"content": f"本站仅限主流 Coding 客户端。{NOTICES[0]}。"}
    endpoint.model.turns = [notice, {"content": "real"}]
    done = await endpoint.llm(retries=2).complete([], [])
    assert (done.text, done.attempts) == ("real", 2)
    endpoint.model.turns = [notice]
    with pytest.raises(ProviderError, match="instead of the model"):
        await endpoint.llm().complete([], [])


@pytest.mark.parametrize(
    ("status", "kind", "calls"),
    [(401, "auth", 1), (402, "billing", 1), (400, "rejected", 1), (503, "unavailable", 2)],
)
async def test_only_temporary_failures_are_repeated(
    endpoint: Endpoint, status: int, kind: str, calls: int
) -> None:
    endpoint.model.turns = [status, status]
    with pytest.raises(ProviderError) as caught:
        await endpoint.llm(retries=2).complete([], [])
    assert caught.value.kind == kind
    assert len(endpoint.model.requests) == calls
    assert "secret-key" not in repr(caught.value) + repr(endpoint.llm().settings)


async def test_billing_problems_do_not_reach_the_spare_model(endpoint: Endpoint) -> None:
    endpoint.model.turns = [402]
    with pytest.raises(ProviderError):
        await LlmChain(endpoint.llm("a"), endpoint.llm("b")).complete([], [])
    assert [r["model"] for r in endpoint.model.requests] == ["a"]


def test_cost_counts_cached_input_separately() -> None:
    usage = Usage(input=1000, cached=600, output=100, calls=1)
    assert usage.cost(Price(10, 20, 1)) == pytest.approx((400 * 10 + 600 * 1 + 100 * 20) / 1e6)
    assert usage.cost(Price(10, 20)) == pytest.approx((1000 * 10 + 100 * 20) / 1e6)
