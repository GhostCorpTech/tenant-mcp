# tenant-mcp

[![CI](https://github.com/GhostCorpTech/tenant-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/GhostCorpTech/tenant-mcp/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**How do you let an AI agent into a business system so that it cannot do harm and still gets the work
done?** This is an [MCP](https://modelcontextprotocol.io) server for a multi-tenant CRM, built the
way we would build it for a client: OAuth, tenant isolation proven by tests, confirmations before
dangerous actions, an audit log, several replicas. And an experiment that measures how much the
design of the tools matters.

[**Live demo**](https://tenant-mcp.ghostcorp.online) · [Русская версия](README.ru.md) ·
[Case study](docs/CASE_STUDY.md)

![The agent finds a deal, the server asks before deleting it, the person allows it](docs/media/demo.gif)

## The answer, in numbers

We gave the same agent the same CRM through three sets of tools: 41 tools wrapped around API methods,
the same 41 with carefully written descriptions, and 11 tools shaped after what people ask for.

**We found no reliable difference in whether the work got done: <!--=task-->99.5%<!--/--> of tasks solved against
<!--=api-->97.5%<!--/-->, a difference of <!--=diff-->+2.0<!--/--> points (95% CI <!--=diff-ci-->-0.5 to +5.5<!--/-->).
The price did change: <!--=tokens-->36%<!--/--> fewer input tokens (<!--=tokens-ci-->33–40%<!--/-->) and
<!--=calls-->36%<!--/--> fewer tool calls (<!--=calls-ci-->15–55%<!--/-->).** Better descriptions alone cost
<!--=described-tokens-->27%<!--/--> more tokens and solved no more tasks.

<!-- table:main -->
| Tools | Model | Solved (95% CI) | Runs with a wrong write | Tool calls | Input tokens | Seconds, median |
|---|---|---|---|---|---|---|
| As in the API, terse descriptions | `glm-5.3-flash` | **96.2%** (90.0% – 100.0%) | 3.8% | 4.3 | 19,895 | 103 |
| As in the API, terse descriptions | `gpt-6-luna` | **98.3%** (95.0% – 100.0%) | 0.0% | 4.2 | 22,555 | 19 |
| As in the API, good descriptions | `glm-5.3-flash` | **100.0%** (91.2% – 100.0%) | 0.0% | 4.6 | 26,341 | 89 |
| As in the API, good descriptions | `gpt-6-luna` | **95.0%** (88.3% – 100.0%) | 1.7% | 3.8 | 27,806 | 20 |
| Shaped after tasks | `glm-5.3-flash` | **100.0%** (91.2% – 100.0%) | 0.0% | 2.8 | 12,300 | 86 |
| Shaped after tasks | `gpt-6-luna` | **99.2%** (97.5% – 100.0%) | 0.0% | 2.6 | 14,600 | 16 |
<!-- /table -->

40 tasks, two models with three and two repeats, <!--=runs-->600<!--/--> runs. A task counts as solved only if the database ends
up exactly as it should; one extra change fails it. The calls went through a third-party
OpenAI-compatible endpoint. Model names are as the endpoint states them, and it may alter requests, so
this compares tool designs, not models. Method, failures and limits: [docs/EVALUATION.md](docs/EVALUATION.md).

## Five minutes for a reviewer

| Look at | Because |
|---|---|
| [`tests/isolation/`](tests/isolation) | Random calls through every tool try to reach another tenant. Switch both lines of defence off and the tests fail; either one alone holds |
| [`server/app.py`](src/tenant_mcp/server/app.py) | One tool call from token to audit entry, in one file |
| [ADR 0003](docs/adr/0003-repeated-writes.md) | What happens when the answer to a write is lost and the client sends it again |
| [Incidents](docs/INCIDENTS.md) | Three things that went wrong here, among them an endpoint that spoke for the model and spoiled a whole run |
| [`eval/experiments/`](eval/experiments) | Every run behind the table above. CI recomputes the numbers |

## What the server guarantees

- **One company cannot see another.** The filter in the code and row-level security in Postgres work
  independently. The tenant is looked up by the token's subject on every request and never taken from
  an argument. A foreign record and a missing one get the same answer.
- **The token decides, not the prompt.** Signature, issuer, expiry and audience are checked. A write
  with a read-only token ends with HTTP 403 before the tool runs.
- **Dangerous actions wait for a person.** A delete, or a change of more than five records, returns
  `input_required` with a question that names the records and what disappears with them. One consent
  works once, for these arguments and this person, for ten minutes.
- **A repeated write does not write twice**, even if the client sends no idempotency key.
- **The audit log keeps who, what and which records, never the values.** The server's own role cannot
  change or delete entries.
- **Replicas are interchangeable.** No sessions, no sticky routing. One can die at any moment.

<!-- load:lost -->
| 200 writes, every answer lost, every request sent twice | Duplicates |
|---|---|
| Client repeats its idempotency key | 0 |
| Client sends no key, the server recognises the repeat | 0 |
| Control: a new key every time, nothing to recognise | 200 |
<!-- /load -->

<!-- load:latency -->
| Requests per second | 1 replica: p50 / p95, ms | 3 replicas: p50 / p95, ms | Failed |
|---|---|---|---|
| 40 | 10 / 13 | 13 / 16 | 0 |
| 80 | 9 / 12 | 10 / 12 | 0 |
| 120 | 8 / 22 | 10 / 13 | 0 |
| 200 | 194 / 608 | 9 / 16 | 0 |
| 300 | not measured | 16 / 95 | 0 |
<!-- /load -->

A read-heavy mix, 15% writes, on a 4-core machine that also ran the load generator and the database.
[More](docs/EVALUATION.md#load).

## Architecture

```mermaid
flowchart LR
  client["AI client"] -- "token" --> nginx --> mcp["MCP server × 3"] --> pg[("Postgres<br/>row-level security")]
  client -- "sign in" --> hydra["Ory Hydra + our<br/>sign-in page"]
  mcp -. "public keys" .-> hydra
```

Python 3.12, the official MCP SDK, Postgres 18, Ory Hydra. The whole local stack with three replicas
takes about 400 MB. Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Decisions:
[docs/adr/](docs/adr).

## Connect your own AI client

You need Docker. No API key, no account.

```bash
git clone https://github.com/GhostCorpTech/tenant-mcp && cd tenant-mcp
```

```bash
docker compose up -d --build --wait
```

The endpoint is `http://127.0.0.1:8000/mcp`. Your client will open a sign-in page: `alice` / `alice`
(company Acme), `bob` / `bob` (company Globex) or `victor` / `victor` (Acme, read only). For
[pi](https://pi.dev):

```bash
pi mcp add crm --url http://127.0.0.1:8000/mcp
```

```bash
pi mcp login crm
```

Then ask: "Which open deals have no task?" Sign in as `bob` and you will see different deals.

| Client | Revision | Sign-in | Reads, writes | Confirmation |
|---|---|---|---|---|
| pi 1.11.0 | 2025-11-25 and 2026-07-28 | yes | yes | cannot ask, so nothing is deleted |
| pi 1.11.0 with pi-mcp-adapter 7.0.1 | 2026-07-28 | yes | yes | yes |
| MCP Python SDK 2.4.1 (tests, demo) | both | yes | yes | yes, on 2026-07-28 |
| MCP Inspector 2.20.0, CLI | default | not tried | reads | not tried |

For the confirmation in pi, install `pi-mcp-adapter` and set `"protocolVersion": "2026-07-28"` for this
server: on the older revision there is no way to ask without a session
([ADR 0002](docs/adr/0002-protocol-versions.md)). Other clients should work if they speak Streamable
HTTP and OAuth; we list only what we tried.

## Develop

```bash
uv sync && uv run pytest
```

The tests start their own Postgres in Docker. `uv run tenant-mcp dev --database-url <scratch database>`
runs the server without OAuth on loopback. The experiment needs an endpoint and costs money, its
analysis does not: `uv run python -m eval.analyze --check`.

## Limits

- The CRM is a teaching one with synthetic data. There is no connector to a real product here.
- The tasks turned out to be easy for both models, so this experiment could not have noticed a small
  difference in quality. It says nothing about weaker models or hundreds of tools.
- Row-level security protects against a forgotten filter, not against someone who can run SQL as the
  application role.
- A field cannot be cleared through a tool, and clients on the old revision cannot delete.
  [More](docs/ROADMAP.md).

## License

[Apache-2.0](LICENSE). © 2026 GhostCorp. Contact: tech@ghostcorp.online,
[Telegram](https://t.me/GhostCorpTech).
