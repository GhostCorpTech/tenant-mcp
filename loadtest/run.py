"""Load test against the compose stack: latency on one and three replicas, and a killed replica.

    uv run python -m loadtest.run latency --replicas 1 --rps 50,100,150
    uv run python -m loadtest.run kill --rps 80
    uv run python -m loadtest.run lost

Open loop: requests start on schedule no matter how slow the answers are, so a slow server shows up
as latency instead of a lower request rate. Results go to loadtest/results/.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import platform
import random
import statistics
import subprocess
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import psycopg
from psycopg.rows import dict_row

from tenant_mcp import provision, sample_data
from tenant_mcp.server.requests import IDEMPOTENCY_META_KEY

RESULTS = Path(__file__).parent / "results"
MCP = "http://127.0.0.1:8000/mcp"
HYDRA = "http://127.0.0.1:4444"
TENANTS = 6
SECONDS = 15
LOST_WRITES = 200
WARMUP_SECONDS = 3
COMPOSE = ["docker", "compose", "-f", "docker-compose.yml", "-f", "loadtest/compose.yml"]
ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "loadtest", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


def compose(*args: str) -> str:
    done = subprocess.run([*COMPOSE, *args], check=True, capture_output=True, text=True)
    return done.stdout


def database_dsn() -> str:
    container = compose("ps", "-q", "postgres").strip()
    address = subprocess.run(
        [
            "docker",
            "inspect",
            "-f",
            "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
            container,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return f"postgresql://postgres:local-superuser@{address}/postgres"


@dataclass
class Company:
    """A tenant with a service account of its own."""

    token: str
    deals: list[int]


async def companies(dsn: str, http: httpx2.AsyncClient) -> list[Company]:
    out = []
    async with await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row) as conn:
        await conn.execute("DELETE FROM crm.tenants WHERE name LIKE 'Load %'")
        for i in range(TENANTS):
            client = (
                await http.post(
                    f"{HYDRA}/oauth2/register",
                    json={
                        "client_name": f"load-{i}",
                        "grant_types": ["client_credentials"],
                        "scope": "crm:read crm:write",
                        "audience": [MCP],
                        "token_endpoint_auth_method": "client_secret_post",
                    },
                )
            ).json()
            answer = await http.post(
                f"{HYDRA}/oauth2/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": client["client_id"],
                    "client_secret": client["client_secret"],
                    "scope": "crm:read crm:write",
                    "audience": MCP,
                },
            )
            tenant = await provision.create_tenant(conn, f"Load {i}")
            await provision.add_member(conn, tenant, client["client_id"])
            await sample_data.fill(conn, tenant, today=dt.date.today())
            cur = await conn.execute("SELECT id FROM crm.deals WHERE tenant_id = %s", (tenant,))
            deals = [row["id"] for row in await cur.fetchall()]
            out.append(Company(answer.json()["access_token"], deals))
    return out


@dataclass
class Sample:
    at: float
    seconds: float
    status: str
    write: str | None = None
    attempts: int = 1


@dataclass
class Load:
    http: httpx2.AsyncClient
    companies: list[Company]
    # What a well-behaved client does with a dropped request: send it again under a new id.
    client_retries: int = 0
    samples: list[Sample] = field(default_factory=list)

    async def one(self, started: float) -> None:
        company = random.choice(self.companies)
        kind = random.random()
        write = None
        arguments: dict[str, Any]
        if kind < 0.7:
            name, arguments = "search_deals", {"without_open_tasks": kind < 0.35}
        elif kind < 0.85:
            name, arguments = "find_customer", {"query": random.choice(["smith", "north", "rail"])}
        else:
            write = f"load {uuid.uuid4()}"
            name = "create_tasks"
            arguments = {"title": write, "deal_ids": [random.choice(company.deals)]}
        key = str(uuid.uuid4())
        begin = time.perf_counter()
        status = ""
        for attempt in range(1, self.client_retries + 2):
            status = await self.send(company, name, arguments, key)
            if status == "ok" or not status.startswith(("transport", "http 5")):
                break
            await asyncio.sleep(0.1 * attempt)
        self.samples.append(
            Sample(begin - started, time.perf_counter() - begin, status, write, attempt)
        )

    async def send(
        self, company: Company, name: str, arguments: dict[str, Any], key: str | None
    ) -> str:
        meta = ENVELOPE | ({IDEMPOTENCY_META_KEY: key} if key else {})
        body = {
            "jsonrpc": "2.0",
            "id": str(uuid.uuid4()),
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments, "_meta": meta},
        }
        headers = {
            "Authorization": f"Bearer {company.token}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2026-07-28",
            "Mcp-Method": "tools/call",
            "Mcp-Name": name,
        }
        try:
            response = await self.http.post(MCP, json=body, headers=headers)
        except httpx2.TransportError as exc:
            return f"transport {type(exc).__name__}"
        if response.status_code != 200:
            return f"http {response.status_code}"
        answer = response.json()
        if "error" in answer:
            return f"rpc {answer['error']['code']}"
        return "tool error" if answer["result"].get("isError") else "ok"

    async def run(self, rps: float, seconds: float) -> None:
        started = time.perf_counter()
        async with asyncio.TaskGroup() as group:
            for i in range(int(rps * seconds)):
                delay = started + i / rps - time.perf_counter()
                if delay > 0:
                    await asyncio.sleep(delay)
                group.create_task(self.one(started))


def percentile(values: list[float], q: float) -> float:
    return statistics.quantiles(values, n=100, method="inclusive")[round(q) - 1]


def describe(samples: list[Sample]) -> dict[str, Any]:
    times = [s.seconds * 1000 for s in samples]
    statuses = Counter(s.status for s in samples)
    return {
        "requests": len(samples),
        "failed": len(samples) - statuses["ok"],
        "statuses": dict(statuses),
        "p50_ms": round(percentile(times, 50), 1),
        "p95_ms": round(percentile(times, 95), 1),
        "p99_ms": round(percentile(times, 99), 1),
    }


def machine() -> dict[str, Any]:
    cpu = next(
        (
            line.split(":")[1].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name")
        ),
        platform.processor(),
    )
    memory = next(
        int(line.split()[1])
        for line in Path("/proc/meminfo").read_text().splitlines()
        if line.startswith("MemTotal")
    )
    return {
        "cpu": cpu,
        "cores": os.cpu_count(),
        "memory_gb": round(memory / 1024**2, 1),
        "note": "load generator, database and all replicas share this machine",
    }


def client() -> httpx2.AsyncClient:
    limits = httpx2.Limits(max_connections=400, max_keepalive_connections=100)
    return httpx2.AsyncClient(timeout=20, limits=limits)


async def latency(replicas: int, rates: list[int]) -> None:
    compose("up", "-d", "--no-build", "--wait", "--scale", f"mcp={replicas}")
    path = RESULTS / f"latency-{replicas}.json"
    rows = []
    async with client() as http:
        load = Load(http, await companies(database_dsn(), http))
        await load.run(20, WARMUP_SECONDS)
        for rps in rates:
            load.samples = []
            await load.run(rps, SECONDS)
            rows.append({"rps": rps, **describe(load.samples)})
            print(replicas, rows[-1], flush=True)
            await asyncio.sleep(1)
    path.write_text(
        json.dumps(
            {"replicas": replicas, "seconds": SECONDS, "machine": machine(), "rates": rows},
            indent=2,
        )
        + "\n"
    )


async def kill(rps: int) -> None:
    """Kill a replica without warning in the middle of the load, then account for every write."""
    compose("up", "-d", "--no-build", "--wait", "--scale", "mcp=3")
    dsn = database_dsn()
    async with client() as http:
        load = Load(http, await companies(dsn, http), client_retries=2)
        await load.run(20, WARMUP_SECONDS)
        load.samples = []

        async def killer() -> float:
            await asyncio.sleep(SECONDS / 3)
            victim = compose("ps", "-q", "mcp").split()[0]
            await asyncio.to_thread(
                subprocess.run, ["docker", "kill", victim], check=True, capture_output=True
            )
            return SECONDS / 3

        killed_at, _ = await asyncio.gather(killer(), load.run(rps, SECONDS))

    sent = {s.write for s in load.samples if s.write}
    acknowledged = {s.write for s in load.samples if s.write and s.status == "ok"}
    async with await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row) as conn:
        cur = await conn.execute(
            "SELECT title, count(*) AS n FROM crm.tasks WHERE title LIKE 'load %' GROUP BY 1"
        )
        stored = {row["title"]: row["n"] for row in await cur.fetchall() if row["title"] in sent}
        cur = await conn.execute(
            "SELECT count(*) AS n FROM crm.audit_log a JOIN crm.tenants t ON t.id = a.tenant_id "
            "WHERE t.name LIKE 'Load %' AND a.outcome = 'replayed'"
        )
        replayed = (await cur.fetchone() or {"n": 0})["n"]
    around = [s for s in load.samples if killed_at <= s.at <= killed_at + 3]
    report = {
        "replicas": 3,
        "rps": rps,
        "seconds": SECONDS,
        "killed_after_s": killed_at,
        "machine": machine(),
        "all": describe(load.samples),
        "three_seconds_after_the_kill": describe(around),
        "requests_the_client_sent_again": sum(s.attempts > 1 for s in load.samples),
        "writes": {
            "sent": len(sent),
            "acknowledged": len(acknowledged),
            "stored": len(stored),
            "stored_more_than_once": sum(n > 1 for n in stored.values()),
            "acknowledged_but_missing": len(acknowledged - stored.keys()),
            "answered_from_a_stored_result": replayed,
        },
    }
    print(json.dumps(report, indent=2))
    (RESULTS / f"kill-{rps}.json").write_text(json.dumps(report, indent=2) + "\n")
    compose("up", "-d", "--no-build", "--wait", "--scale", "mcp=3")


async def lost() -> None:
    """Every write succeeds, its answer is lost, and the client sends the request again.

    A kill rarely hits the moment between commit and answer, so this makes it happen every time.
    `new_key_each_time` is the control: the server cannot recognise the repeat and writes twice.
    """
    compose("up", "-d", "--no-build", "--wait", "--scale", "mcp=3")
    dsn = database_dsn()
    report: dict[str, Any] = {"writes_per_case": LOST_WRITES}
    async with client() as http:
        load = Load(http, await companies(dsn, http))
        for case in ("same_key", "no_key", "new_key_each_time"):
            titles = [f"lost {uuid.uuid4()}" for _ in range(LOST_WRITES)]

            async def twice(title: str, case: str = case) -> tuple[str, str]:
                company = random.choice(load.companies)
                arguments = {"title": title, "deal_ids": [random.choice(company.deals)]}
                key = None if case == "no_key" else str(uuid.uuid4())
                first = await load.send(company, "create_tasks", arguments, key)
                if case == "new_key_each_time":
                    key = str(uuid.uuid4())
                return first, await load.send(company, "create_tasks", arguments, key)

            answers = []
            for start in range(0, LOST_WRITES, 20):
                batch = titles[start : start + 20]
                answers += await asyncio.gather(*(twice(title) for title in batch))
            async with await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row) as conn:
                cur = await conn.execute(
                    "SELECT count(*) AS stored, count(DISTINCT title) AS wanted "
                    "FROM crm.tasks WHERE title = ANY(%s)",
                    (titles,),
                )
                row = await cur.fetchone() or {}
            report[case] = {
                "both_answers_ok": sum(pair == ("ok", "ok") for pair in answers),
                "duplicates": row["stored"] - row["wanted"],
            }
    print(json.dumps(report, indent=2))
    (RESULTS / "lost-answers.json").write_text(json.dumps(report, indent=2) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    modes = parser.add_subparsers(dest="mode", required=True)
    one = modes.add_parser("latency")
    one.add_argument("--replicas", type=int, required=True)
    one.add_argument("--rps", default="50,100,150")
    two = modes.add_parser("kill")
    two.add_argument("--rps", type=int, default=60)
    modes.add_parser("lost")
    args = parser.parse_args()
    RESULTS.mkdir(exist_ok=True)
    if args.mode == "latency":
        asyncio.run(latency(args.replicas, [int(r) for r in args.rps.split(",")]))
    elif args.mode == "kill":
        asyncio.run(kill(args.rps))
    else:
        asyncio.run(lost())


if __name__ == "__main__":
    main()
