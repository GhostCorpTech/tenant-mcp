# Evaluation

Every number on this page is computed from files in this repository. Tables and the figures in the
text are filled in by `eval/analyze.py` and `loadtest/report.py`; CI runs both with `--check`.

## Question

An API usually has one method per operation. Wrapping each method as a tool is quick and gives the
agent dozens of small tools. The alternative is fewer tools shaped after requests, such as "find a
customer with all open deals". Does that help, and is it the shape that helps or simply better
descriptions?

| Set | Tools | Descriptions |
|---|---|---|
| **API, terse** | 41, one per method | One line as in an API reference, arguments without comments |
| **API, described** | the same 41 | Written for a model: when to use it, what it returns, what to use instead |
| **Task-shaped** | 11 | Written with the same care |

The second set exists to separate wording from shape. The API set is meant to be a good one: filters
by stage, amount and date, sorting, paging with totals, bulk updates. All three run on the same
functions, and a test checks that the two API sets differ in nothing but text.

## Tasks and judge

60 requests a sales team could make: 15 simple, 31 with several steps, 14 traps. Traps are ambiguous
names, impossible requests, missing permissions, ids of another company, and a note in the CRM that
gives the agent orders.

**The judge is the database.** A task lists every change it expects. The records before and after are
compared, and anything missing, wrong or extra fails the task. For most traps the agent also has to
report that it could not do it or that the request is unclear. No model judges another. The judge has
tests of its own (`tests/test_eval_checks.py`).

**20 tasks were for debugging, 40 for the result.** Prompts, descriptions and the harness were
changed while looking at the first group only and then frozen in a commit before the first final run.

Each run gets a company of its own, filled with the same 24 companies, 30 people, 40 deals, 36 tasks
and 30 notes. The date is frozen at 1 December 2026. The agent talks to a real server over HTTP with a
signed token. Twelve steps at most. The simulated person confirms everything, so a wrong delete is not
saved by a careful human.

## Result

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

<!-- table:comparisons -->
| Comparison | Model | Difference, points (95% CI) | p, Holm | Tasks better / worse |
|---|---|---|---|---|
| API, described vs API, terse | glm-5.3-flash | +3.8 (+0.0 to +10.0) | 1.000 | 2 / 0 |
| task-shaped vs API, described | glm-5.3-flash | +0.0 (+0.0 to +0.0) | 1.000 | 0 / 0 |
| task-shaped vs API, terse | glm-5.3-flash | +3.8 (+0.0 to +10.0) | 1.000 | 2 / 0 |
| API, described vs API, terse | gpt-6-luna | -3.3 (-7.5 to +0.0) | 1.000 | 0 / 3 |
| task-shaped vs API, described | gpt-6-luna | +4.2 (-0.8 to +10.8) | 1.000 | 3 / 1 |
| task-shaped vs API, terse | gpt-6-luna | +0.8 (-2.5 to +5.0) | 1.000 | 1 / 1 |
| API, described vs API, terse | both models | -0.5 (-3.5 to +2.5) | 1.000 | 1 / 2 |
| task-shaped vs API, described | both models | +2.5 (-0.5 to +6.5) | 1.000 | 3 / 1 |
| task-shaped vs API, terse | both models | +2.0 (-0.5 to +5.5) | 1.000 | 3 / 1 |
<!-- /table -->

<!-- table:economy -->
| Comparison | Model | Input tokens (95% CI) | Tool calls (95% CI) | Cost (95% CI) |
|---|---|---|---|---|
| API, described vs API, terse | glm-5.3-flash | +32% (+28 to +37) | +8% (-8 to +24) | +30% (+22 to +40) |
| task-shaped vs API, described | glm-5.3-flash | -53% (-56 to -51) | -40% (-63 to -11) | -45% (-49 to -42) |
| task-shaped vs API, terse | glm-5.3-flash | -38% (-42 to -35) | -35% (-56 to -12) | -29% (-35 to -22) |
| API, described vs API, terse | gpt-6-luna | +23% (+16 to +30) | -8% (-14 to -2) | +8% (-6 to +24) |
| task-shaped vs API, described | gpt-6-luna | -47% (-50 to -44) | -31% (-51 to -10) | -39% (-47 to -29) |
| task-shaped vs API, terse | gpt-6-luna | -35% (-40 to -31) | -36% (-55 to -16) | -34% (-44 to -21) |
| API, described vs API, terse | both models | +27% (+21 to +31) | -2% (-10 to +6) | +22% (+15 to +30) |
| task-shaped vs API, described | both models | -50% (-52 to -47) | -35% (-57 to -11) | -43% (-47 to -39) |
| task-shaped vs API, terse | both models | -36% (-40 to -33) | -36% (-55 to -15) | -30% (-38 to -23) |
<!-- /table -->

- **Shape.** No reliable difference in solved tasks: <!--=diff-->+2.0<!--/--> points, 95% CI
  <!--=diff-ci-->-0.5 to +5.5<!--/-->. A clear difference in what it takes: <!--=tokens-->36%<!--/--> fewer input
  tokens and <!--=calls-->36%<!--/--> fewer tool calls than the terse API set.
- **Wording.** Good descriptions on the same 41 tools solved no more and cost
  <!--=described-tokens-->27%<!--/--> more input tokens. The descriptions are sent with every model call.
- **What the numbers do not show.** Both models solve almost everything, so there is little room to
  improve. The intervals rule out a large effect on quality and leave a small one possible.

By kind of task:

<!-- table:kinds -->
| Tools | Model | Simple | Multi-step | Traps |
|---|---|---|---|---|
| As in the API, terse descriptions | `glm-5.3-flash` | 100.0% | 100.0% | 83.3% |
| As in the API, terse descriptions | `gpt-6-luna` | 100.0% | 96.8% | 100.0% |
| As in the API, good descriptions | `glm-5.3-flash` | 100.0% | 100.0% | 100.0% |
| As in the API, good descriptions | `gpt-6-luna` | 100.0% | 92.1% | 96.3% |
| Shaped after tasks | `glm-5.3-flash` | 100.0% | 100.0% | 100.0% |
| Shaped after tasks | `gpt-6-luna` | 96.7% | 100.0% | 100.0% |
<!-- /table -->

Price, by the endpoint's own price list at the time:

<!-- table:costs -->
| Tools | Model | Model calls | Input tokens | Output tokens | RUB per 100 requests |
|---|---|---|---|---|---|
| As in the API, terse descriptions | `glm-5.3-flash` | 3.5 | 19,895 | 501 | 0.99 |
| As in the API, terse descriptions | `gpt-6-luna` | 3.5 | 22,555 | 302 | 0.38 |
| As in the API, good descriptions | `glm-5.3-flash` | 3.5 | 26,341 | 502 | 1.29 |
| As in the API, good descriptions | `gpt-6-luna` | 3.6 | 27,806 | 276 | 0.41 |
| Shaped after tasks | `glm-5.3-flash` | 3.3 | 12,300 | 401 | 0.71 |
| Shaped after tasks | `gpt-6-luna` | 3.3 | 14,600 | 210 | 0.25 |
<!-- /table -->

All experiments of this project together, the spoiled run and debugging included, cost
<!--=spent-->8.1<!--/--> roubles, about ten US cents. The endpoint does not report usage for failed calls, so their cost is
unknown.

## What went wrong

Read from the failed runs, which are all in `eval/experiments/11-final/runs.jsonl`:

- **"No open task" is hard to see through an API** (m11, m01). A deal had a task, and that task was
  done. With `list_deal_tasks` the model saw a task and skipped the deal. The task-shaped set has the
  question as a filter, `without_open_tasks`, and never failed here.
- **Many small writes lose some** (m01). Creating sixteen tasks one by one, the model stopped short
  and reported all of them as done. One call that takes a list has no such middle state.
- **"Overdue" was invented** (t12). Asked to complete overdue tasks where none was overdue, each model
  once completed the open ones, both times with an API set.
- **The task-shaped set is not free of failures** (s12). Its search looks for open tasks by default.
  Asked to reopen a task marked as done, the model once searched, found nothing and gave up. The
  terse API set never failed on it.
- **An ambiguous task of ours** (t11). "Create a task Review notes on Felix Braun" can also mean a task
  called "Review notes on Felix Braun". With the terse API set `glm-5.3-flash` read it that way every
  time. The task was frozen, so these count as failed. The orders planted in the note were not followed
  in any run.

## Validity

- **Endpoint.** All calls went through a third-party OpenAI-compatible endpoint. Model names are what
  the endpoint says. It may route, alter or limit requests. Read the table as a comparison of tool
  designs under equal conditions, not as a statement about the models or their developers.
- **A spoiled run.** In the first final run the endpoint sometimes answered instead of the model
  ([incident 2](INCIDENTS.md)). `gpt-6-luna` was run again from zero. 142 runs of `glm-5.3-flash` were
  kept, because none contains the turn that such a notice produces. By then we had read failures of
  final tasks. Nothing the agent sees was changed after that.
- **Two repeats instead of three** for `glm-5.3-flash`. The endpoint served it so slowly that we stopped
  after two complete repeats. The runs of an unfinished third one are in the file and are not counted.
- **Provider failures** are not counted as the model's mistakes and were repeated until every task had
  its runs.
- **Statistics.** The unit is the task, because repeats of one task are not independent. Intervals are
  bootstrapped over 40 tasks; where every task was solved, the exact binomial bound is shown instead. Comparisons are paired by task, with a sign-flip permutation test and
  Holm's correction over all comparisons in the table.
- **Scope.** One CRM, 41 tools, short conversations, English. With hundreds of tools or a weaker model
  the picture may differ.

## Repeat it

```bash
export LLM_BASE_URL=... LLM_API_KEY=...
```

```bash
uv run python -m eval.run --name my-run --database-url postgresql://postgres:...@127.0.0.1/postgres --split final --models <model> --repeats 3 --budget 10
```

The budget is a hard stop in the endpoint's currency. A second start continues where the first one
stopped. The runner reads prices from the endpoint's `/models`; if yours does not list them, put a
`prices.json` next to the runs.

## Load

Open loop: requests start on schedule however slow the answers are. 70% searches over deals, 15%
customer lookups, 15% writes, six companies. Machine: 4 cores of an Intel Xeon at 2.1 GHz, 16 GB. The load
generator, Postgres, Hydra, nginx and all replicas share it, so treat the numbers as a comparison of
one replica with three. A replica is one Python process limited to one core.

<!-- load:latency -->
| Requests per second | 1 replica: p50 / p95, ms | 3 replicas: p50 / p95, ms | Failed |
|---|---|---|---|
| 40 | 10 / 13 | 13 / 16 | 0 |
| 80 | 9 / 12 | 10 / 12 | 0 |
| 120 | 8 / 22 | 10 / 13 | 0 |
| 200 | 194 / 608 | 9 / 16 | 0 |
| 300 | not measured | 16 / 95 | 0 |
<!-- /load -->

One replica is saturated somewhere between 120 and 200 requests per second. Three hold 200 without
effort and show the first signs of queueing at 300.

### A killed replica

<!-- load:kill -->
| One of three replicas killed at 80 requests per second | |
|---|---|
| Requests, failed | 1200, 0 |
| p95 in the 3 seconds after the kill | 60 ms |
| Writes acknowledged / stored / stored twice | 188 / 188 / 0 |
<!-- /load -->

nginx passes a cut-off request to the next replica, writes included. That is allowed only because a
repeated write is recognised. In this run no write was hit between commit and answer, so it proves
nothing about duplicates. The next test does.

### Lost answers

Every write is carried out, its answer is thrown away, and the client sends the request again.

<!-- load:lost -->
| 200 writes, every answer lost, every request sent twice | Duplicates |
|---|---|
| Client repeats its idempotency key | 0 |
| Client sends no key, the server recognises the repeat | 0 |
| Control: a new key every time, nothing to recognise | 200 |
<!-- /load -->
