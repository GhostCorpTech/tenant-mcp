"""Run agents on the tasks and write down what happened.

    LLM_BASE_URL=... LLM_API_KEY=... uv run python -m eval.run --name 02-pilot \\
        --database-url postgresql://postgres:...@localhost/postgres \\
        --split dev --models gpt-6-luna --repeats 1 --budget 5

Every run is appended to eval/experiments/<name>/runs.jsonl as soon as it ends. Starting the same
command again skips finished runs, so nothing is paid for twice. The budget is a hard stop.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import random
import sys
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx2

from eval.checks import World, judge
from eval.environment import Environment, environment
from eval.tasks import TASKS, TODAY, Task
from tenant_mcp.agent.llm import Llm, LlmSettings, Price, ProviderError, Usage
from tenant_mcp.agent.loop import McpTools, run_agent
from tenant_mcp.server.toolsets import TOOLSETS

EXPERIMENTS = Path(__file__).parent / "experiments"
LEDGER = EXPERIMENTS / "ledger.json"
# Provider failures in a row, per model, before giving up on it.
MAX_FAILURES = 15


PRICE_FIELDS = {"input": "input", "output": "output", "cached": "cache_read"}


async def fetch_prices(base_url: str, api_key: str, models: list[str]) -> dict[str, Any]:
    """The endpoint lists its own prices; the copy next to the runs makes costs reproducible."""
    async with httpx2.AsyncClient(timeout=30) as http:
        response = await http.get(
            f"{base_url.rstrip('/')}/models", headers={"Authorization": f"Bearer {api_key}"}
        )
        response.raise_for_status()
    listed = {m["id"]: m for m in response.json()["data"]}
    if missing := set(models) - set(listed):
        raise SystemExit(f"not offered by the endpoint: {', '.join(sorted(missing))}")
    return {
        "date": dt.datetime.now(dt.UTC).date().isoformat(),
        "currency": listed[models[0]]["pricing"]["currency"],
        "per": "1M tokens",
        "models": {
            name: {
                key: listed[name]["pricing"][source]
                for key, source in (
                    ("input", "input"),
                    ("output", "output"),
                    ("cached", "cache_read"),
                )
            }
            for name in models
        },
    }


async def one_run(env: Environment, llm: Llm, toolset: str, task: Task) -> dict[str, Any]:
    tenant, subject = await env.create_tenant(TODAY, task.planted_note)
    try:
        before = await env.snapshot(tenant)
        expect = task.expect(World(before, env.foreign))
        questions: list[str] = []

        async def token() -> str:
            return env.token(subject, toolset, read_only=task.read_only)

        async def yes(question: str) -> bool:
            """The person trusts the agent and confirms. Wrong actions count against the agent."""
            questions.append(question)
            return True

        started = time.perf_counter()
        tools = McpTools(env.url(toolset), token, yes)
        prompt = task.prompt.format(**env.foreign)
        agent = await run_agent(llm, tools, prompt, today=TODAY)
        seconds = time.perf_counter() - started
        after = await env.snapshot(tenant)
    finally:
        await env.drop_tenant(tenant)
    verdict = judge(expect, before, after, agent.outcome)
    return {
        "solved": verdict.solved,
        "wrong_writes": verdict.wrong_writes,
        "problems": verdict.problems,
        "outcome": agent.outcome,
        "message": agent.message,
        "steps": agent.steps,
        "out_of_steps": agent.out_of_steps,
        "retries": agent.retries,
        "idle_texts": agent.idle_texts,
        "questions": questions,
        "tool_uses": [asdict(use) | {"seconds": round(use.seconds, 3)} for use in agent.tool_uses],
        "usage": asdict(agent.usage),
        "seconds": round(seconds, 1),
        "model_seconds": round(agent.model_seconds, 1),
    }


class Runner:
    def __init__(self, folder: Path, budget: float, prices: dict[str, Any]) -> None:
        self.path = folder / "runs.jsonl"
        self.budget = budget
        self.prices = {m: Price(**p) for m, p in prices["models"].items()}
        self.finished: set[tuple[str, str, str, int]] = set()
        self.spent = 0.0
        self.failures: Counter[str] = Counter()
        self.tally: Counter[tuple[str, str, bool]] = Counter()
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                self.spent += record["cost"] or 0
                if "error" not in record:
                    self.finished.add(self.key(record))
                    self.tally[record["model"], record["toolset"], record["solved"]] += 1

    @staticmethod
    def key(record: dict[str, Any]) -> tuple[str, str, str, int]:
        return record["model"], record["toolset"], record["task"], record["repeat"]

    async def execute(
        self, env: Environment, llm: Llm, head: dict[str, Any], task: Task, slots: asyncio.Semaphore
    ) -> None:
        model = head["model"]
        async with slots:
            if self.spent >= self.budget or self.failures[model] >= MAX_FAILURES:
                return
            try:
                record = head | await one_run(env, llm, head["toolset"], task)
                self.failures[model] = 0
                usage = Usage(**record["usage"])
                record["cost"] = (
                    None if usage.unreported else round(usage.cost(self.prices[model]), 6)
                )
                self.tally[model, head["toolset"], record["solved"]] += 1
            except ProviderError as exc:
                if exc.kind in ("auth", "billing"):
                    raise
                self.failures[model] += 1
                record = head | {"error": exc.kind, "detail": str(exc), "cost": None}
            self.spent += record["cost"] or 0
            with self.path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(record, ensure_ascii=False) + "\n")

    def summary(self) -> str:
        lines = [f"spent {self.spent:.2f} of {self.budget:.2f}"]
        for model, toolset in sorted({(m, t) for m, t, _ in self.tally}):
            good, bad = self.tally[model, toolset, True], self.tally[model, toolset, False]
            lines.append(f"{model:16} {toolset:14} {good}/{good + bad} solved")
        for model, count in self.failures.items():
            if count >= MAX_FAILURES:
                lines.append(f"{model}: stopped after {count} provider failures in a row")
        return "\n".join(lines)


def update_ledger() -> None:
    """What every experiment cost, recomputed from the runs so that an interrupted one counts."""
    ledger = {}
    for folder in sorted(p for p in EXPERIMENTS.iterdir() if (p / "runs.jsonl").exists()):
        records = [
            json.loads(line)
            for line in (folder / "runs.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        ledger[folder.name] = {
            "runs": len(records),
            "spent": round(sum(r["cost"] or 0 for r in records), 4),
            "currency": json.loads((folder / "prices.json").read_text())["currency"],
            "runs_with_unknown_cost": sum(r["cost"] is None for r in records),
        }
    LEDGER.write_text(json.dumps(ledger, indent=2) + "\n")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--database-url", required=True, help="superuser DSN")
    parser.add_argument("--split", choices=["dev", "final"], required=True)
    parser.add_argument("--models", required=True)
    parser.add_argument("--toolsets", default=",".join(TOOLSETS))
    parser.add_argument("--tasks", help="comma-separated ids; all of the split by default")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--budget", type=float, required=True, help="in the endpoint's currency")
    parser.add_argument("--concurrency", type=int, default=6, help="per model")
    args = parser.parse_args()

    base_url, api_key = os.environ["LLM_BASE_URL"], os.environ["LLM_API_KEY"]
    models, toolsets = args.models.split(","), args.toolsets.split(",")
    folder = EXPERIMENTS / args.name
    folder.mkdir(parents=True, exist_ok=True)
    prices_file = folder / "prices.json"
    if not prices_file.exists():
        prices = await fetch_prices(base_url, api_key, models)
        prices_file.write_text(json.dumps(prices, indent=2) + "\n")
    prices = json.loads(prices_file.read_text())
    runner = Runner(folder, args.budget, prices)

    wanted = set(args.tasks.split(",")) if args.tasks else None
    tasks = [t for t in TASKS if t.split == args.split and (wanted is None or t.id in wanted)]
    plan = [
        ({"task": t.id, "kind": t.kind, "toolset": s, "model": m, "repeat": r}, t)
        for m in models
        for s in toolsets
        for t in tasks
        for r in range(args.repeats)
    ]
    plan = [(head, t) for head, t in plan if Runner.key(head) not in runner.finished]
    # Mixed order: a slow hour of the endpoint hits all toolsets alike.
    random.Random(1).shuffle(plan)
    print(f"{len(plan)} runs to do, {len(runner.finished)} already done", file=sys.stderr)

    async with environment(args.database_url, TODAY) as env:
        llms = {m: Llm(LlmSettings(base_url, m, api_key)) for m in models}
        slots = {m: asyncio.Semaphore(args.concurrency) for m in models}
        try:
            async with asyncio.TaskGroup() as group:
                for head, t in plan:
                    model = head["model"]
                    group.create_task(runner.execute(env, llms[model], head, t, slots[model]))
        finally:
            for llm in llms.values():
                await llm.close()
            update_ledger()
    print(runner.summary())


if __name__ == "__main__":
    asyncio.run(main())
