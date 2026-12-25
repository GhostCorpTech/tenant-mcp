"""Streaming client for an OpenAI-compatible endpoint, with usage and cost accounting.

Always streams: the endpoint used for the experiment cut most non-streaming calls of one model off
after a minute, while streaming calls went through.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx2

logger = logging.getLogger(__name__)

type Message = dict[str, Any]
type ErrorKind = Literal["auth", "billing", "rejected", "unavailable"]


class ProviderError(Exception):
    """The endpoint failed. Never counted as the model's mistake."""

    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True, slots=True)
class Price:
    """Per million tokens."""

    input: float
    output: float
    cached: float | None = None


@dataclass(slots=True)
class Usage:
    input: int = 0
    cached: int = 0
    output: int = 0
    calls: int = 0
    # Calls whose usage the endpoint did not report: their cost is unknown, not zero.
    unreported: int = 0

    def add(self, other: Usage) -> None:
        for name in ("input", "cached", "output", "calls", "unreported"):
            setattr(self, name, getattr(self, name) + getattr(other, name))

    def cost(self, price: Price) -> float:
        cached = price.input if price.cached is None else price.cached
        fresh = self.input - self.cached
        return (fresh * price.input + self.cached * cached + self.output * price.output) / 1e6


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass(slots=True)
class Completion:
    text: str
    tool_calls: list[ToolCall]
    usage: Usage
    seconds: float
    attempts: int = 1
    model: str = ""


# Texts an endpoint has put in place of a model's answer, with status 200 (docs/INCIDENTS.md).
# This one says "the current client is not supported".
NOTICES = ("当前客户端不支持",)


@dataclass(frozen=True, slots=True)
class LlmSettings:
    base_url: str
    model: str
    api_key: str = field(repr=False, default="")
    max_tokens: int = 3000
    timeout_s: float = 90
    retries: int = 4
    # A stalled stream is cut off and retried after this long without a single byte.
    idle_timeout_s: float = 30
    # An answer without tool calls that contains one of these came from the endpoint, not a model.
    notices: tuple[str, ...] = NOTICES


class Llm:
    def __init__(self, settings: LlmSettings, http: httpx2.AsyncClient | None = None) -> None:
        self.settings = settings
        self._http = http or httpx2.AsyncClient()

    async def close(self) -> None:
        await self._http.aclose()

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
        on_text: Callable[[str], Awaitable[None]] | None = None,
    ) -> Completion:
        started = time.perf_counter()
        for attempt in range(1, self.settings.retries + 1):
            try:
                async with asyncio.timeout(self.settings.timeout_s):
                    done = await self._once(messages, tools, on_text)
            except (TimeoutError, httpx2.TransportError) as exc:
                error = ProviderError("unavailable", type(exc).__name__)
            except ProviderError as exc:
                if exc.kind != "unavailable":
                    raise
                error = exc
            else:
                done.seconds = time.perf_counter() - started
                done.attempts = attempt
                done.model = self.settings.model
                return done
            if attempt < self.settings.retries:
                await asyncio.sleep(2**attempt * 0.5)
        raise error

    async def _once(
        self,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
        on_text: Callable[[str], Awaitable[None]] | None,
    ) -> Completion:
        body = {
            "model": self.settings.model,
            "messages": list(messages),
            "tools": list(tools),
            "max_tokens": self.settings.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        text: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        usage: Usage | None = None
        async with self._http.stream(
            "POST",
            f"{self.settings.base_url.rstrip('/')}/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {self.settings.api_key}"},
            timeout=httpx2.Timeout(self.settings.timeout_s, read=self.settings.idle_timeout_s),
        ) as response:
            if response.status_code != 200:
                raise _refusal(response.status_code)
            async for line in response.aiter_lines():
                if not line.startswith("data:") or line.endswith("[DONE]"):
                    continue
                chunk = json.loads(line[5:])
                if chunk.get("error"):
                    raise ProviderError("unavailable", "error inside the stream")
                if reported := chunk.get("usage"):
                    usage = _usage(reported)
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if piece := delta.get("content"):
                        text.append(piece)
                        if on_text:
                            await on_text(piece)
                    for part in delta.get("tool_calls") or []:
                        call = calls.setdefault(
                            part.get("index", 0), {"id": "", "name": "", "arguments": ""}
                        )
                        function = part.get("function") or {}
                        call["id"] = call["id"] or part.get("id") or ""
                        call["name"] += function.get("name") or ""
                        call["arguments"] += function.get("arguments") or ""
        if not text and not calls:
            raise ProviderError("unavailable", "empty answer")
        said = "".join(text)
        if not calls and any(notice in said for notice in self.settings.notices):
            raise ProviderError("unavailable", "the endpoint answered instead of the model")
        return Completion(
            said,
            [
                ToolCall(c["id"] or f"call_{i}", c["name"], c["arguments"] or "{}")
                for i, c in sorted(calls.items())
            ],
            usage or Usage(calls=1, unreported=1),
            0.0,
        )


class LlmChain:
    """The first model that answers. Later ones are used only while earlier ones are failing."""

    def __init__(self, *models: Llm) -> None:
        self._models = models

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
        on_text: Callable[[str], Awaitable[None]] | None = None,
    ) -> Completion:
        for llm in self._models[:-1]:
            try:
                return await llm.complete(messages, tools, on_text)
            except ProviderError as exc:
                if exc.kind in ("auth", "billing"):
                    raise  # another model of the same account would fail the same way
                logger.warning("%s failed (%s), trying the next model", llm.settings.model, exc)
        return await self._models[-1].complete(messages, tools, on_text)

    async def close(self) -> None:
        for llm in self._models:
            await llm.close()


def _usage(reported: Mapping[str, Any]) -> Usage:
    details = reported.get("prompt_tokens_details") or {}
    return Usage(
        input=reported.get("prompt_tokens") or 0,
        cached=details.get("cached_tokens") or 0,
        output=reported.get("completion_tokens") or 0,
        calls=1,
    )


def _refusal(status: int) -> ProviderError:
    kinds: dict[int, ErrorKind] = {401: "auth", 403: "auth", 402: "billing"}
    if status in kinds:
        return ProviderError(kinds[status], f"HTTP {status}")
    if status == 429 or status >= 500:
        return ProviderError("unavailable", f"HTTP {status}")
    # Only the status: a response body may name the endpoint or quote the user.
    return ProviderError("rejected", f"HTTP {status}")
