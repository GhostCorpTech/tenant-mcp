"""Every published number of the experiment, from the committed runs. No network, no API key.

    uv run python -m eval.analyze            # recompute results.json and the tables in the docs
    uv run python -m eval.analyze --check    # fail if anything published differs from the runs

Statistics: the unit is the task, not the run, because repeats of one task are not independent.
Intervals are bootstrapped over tasks. Comparisons are paired by task with a sign-flip permutation
test, and p-values are corrected with Holm's method over all comparisons shown.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eval.tasks import TASKS

ROOT = Path(__file__).parent.parent
FINAL = ROOT / "eval/experiments/11-final"
RESULTS = ROOT / "eval/results.json"
TOOLSETS = ("api", "api-described", "task")
TITLES = {
    "api": "As in the API, terse descriptions",
    "api-described": "As in the API, good descriptions",
    "task": "Shaped after tasks",
}
SHORT = {"api": "API, terse", "api-described": "API, described", "task": "task-shaped"}
COMPARISONS = (("api-described", "api"), ("task", "api-described"), ("task", "api"))
RESAMPLES = 10_000
# How many repeats of each task count, per model. The lower one is explained in
# docs/EVALUATION.md.
REPEATS = {"gpt-6-luna": 3, "glm-5.3-flash": 2}

type Run = dict[str, Any]
type PerTask = dict[str, float]


def load(folder: Path) -> list[Run]:
    lines = (folder / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def per_task(runs: list[Run], value: Callable[[Run], float]) -> PerTask:
    """Mean over the repeats of each task."""
    grouped: dict[str, list[float]] = {}
    for run in runs:
        grouped.setdefault(run["task"], []).append(value(run))
    return {task: statistics.fmean(values) for task, values in sorted(grouped.items())}


def interval(values: list[float]) -> list[float]:
    """95% percentile bootstrap over tasks."""
    if set(values) == {1.0}:
        # Resampling perfect scores gives perfect scores. The exact binomial bound does not
        # pretend that 40 out of 40 proves certainty.
        return [round(0.025 ** (1 / len(values)), 4), 1.0]
    rng = random.Random(20261225)
    n = len(values)
    means = sorted(statistics.fmean(rng.choices(values, k=n)) for _ in range(RESAMPLES))
    return [round(means[int(RESAMPLES * 0.025)], 4), round(means[int(RESAMPLES * 0.975)], 4)]


def sign_flip_p(differences: list[float]) -> float:
    """How often random signs give a mean at least as far from zero."""
    observed = abs(sum(differences))
    nonzero = [d for d in differences if d]
    if not nonzero:
        return 1.0
    rng = random.Random(20261225)
    rounds = 20_000
    hits = sum(
        abs(sum(d if rng.random() < 0.5 else -d for d in nonzero)) >= observed - 1e-12
        for _ in range(rounds)
    )
    return (hits + 1) / (rounds + 1)


def holm(p_values: list[float]) -> list[float]:
    order = sorted(range(len(p_values)), key=lambda i: p_values[i])
    adjusted = [0.0] * len(p_values)
    worst = 0.0
    for rank, i in enumerate(order):
        worst = max(worst, min(1.0, (len(p_values) - rank) * p_values[i]))
        adjusted[i] = worst
    return adjusted


def ratio_interval(ours: list[float], base: list[float]) -> list[float]:
    """95% bootstrap interval of a ratio of means, resampling tasks in pairs."""
    rng = random.Random(20261225)
    n = len(ours)
    ratios = []
    for _ in range(RESAMPLES):
        picked = rng.choices(range(n), k=n)
        ratios.append(sum(ours[i] for i in picked) / sum(base[i] for i in picked))
    ratios.sort()
    return [round(ratios[int(RESAMPLES * q)], 4) for q in (0.025, 0.975)]


def solved(run: Run) -> float:
    return float(run["solved"])


def describe(runs: list[Run]) -> dict[str, Any]:
    rates = per_task(runs, solved)
    kinds = {task.id: task.kind for task in TASKS}
    costs = [run["cost"] for run in runs if run["cost"] is not None]
    return {
        "runs": len(runs),
        "tasks": len(rates),
        "solved": round(statistics.fmean(rates.values()), 4),
        "solved_ci": interval(list(rates.values())),
        "solved_by_kind": {
            kind: round(statistics.fmean(v for t, v in rates.items() if kinds[t] == kind), 4)
            for kind in ("simple", "multi", "trap")
        },
        "runs_with_wrong_writes": round(
            statistics.fmean(per_task(runs, lambda r: float(r["wrong_writes"] > 0)).values()), 4
        ),
        "tool_calls": round(statistics.fmean(len(r["tool_uses"]) for r in runs), 2),
        "model_calls": round(statistics.fmean(r["usage"]["calls"] for r in runs), 2),
        "input_tokens": round(statistics.fmean(r["usage"]["input"] for r in runs)),
        "output_tokens": round(statistics.fmean(r["usage"]["output"] for r in runs)),
        "cost_per_100": round(100 * statistics.fmean(costs), 4),
        "median_seconds": round(statistics.median(r["seconds"] for r in runs), 1),
    }


def compare(better: PerTask, base: PerTask) -> dict[str, Any]:
    if better.keys() != base.keys():
        raise SystemExit("the toolsets were not run on the same tasks")
    differences = [better[task] - base[task] for task in base]
    return {
        "difference": round(statistics.fmean(differences), 4),
        "ci": interval(differences),
        "p": sign_flip_p(differences),
        "tasks_better": sum(d > 0 for d in differences),
        "tasks_worse": sum(d < 0 for d in differences),
    }


def economy(ours: list[Run], base: list[Run]) -> dict[str, Any]:
    """How much of a resource one toolset needs relative to another on the same tasks."""
    out: dict[str, Any] = {}
    measures: dict[str, Callable[[Run], float]] = {
        "input_tokens": lambda r: r["usage"]["input"],
        "tool_calls": lambda r: len(r["tool_uses"]),
        "cost": lambda r: r["cost"] or 0,
    }
    for name, value in measures.items():
        a, b = list(per_task(ours, value).values()), list(per_task(base, value).values())
        out[name] = {"ratio": round(sum(a) / sum(b), 4), "ci": ratio_interval(a, b)}
    return out


def analyze() -> dict[str, Any]:
    every = load(FINAL)
    runs = [r for r in every if "error" not in r and r["repeat"] < REPEATS[r["model"]]]
    models = sorted({r["model"] for r in runs})
    final_tasks = {task.id for task in TASKS if task.split == "final"}
    for model in models:
        for toolset in TOOLSETS:
            mine = [r for r in runs if (r["model"], r["toolset"]) == (model, toolset)]
            keys = {(r["task"], r["repeat"]) for r in mine}
            if len(mine) != len(keys) or len(keys) != len(final_tasks) * REPEATS[model]:
                raise SystemExit(f"{model}/{toolset}: {len(mine)} runs, the design needs all")

    def select(toolset: str, model: str | None = None) -> list[Run]:
        return [r for r in runs if r["toolset"] == toolset and model in (None, r["model"])]

    table = {m: {t: describe(select(t, m)) for t in TOOLSETS} for m in models}
    pooled = {t: describe(select(t)) for t in TOOLSETS}
    comparisons = [
        {
            "scope": model or "both models",
            "toolset": a,
            "against": b,
            **compare(per_task(select(a, model), solved), per_task(select(b, model), solved)),
            "economy": economy(select(a, model), select(b, model)),
        }
        for model in ([*models, None] if len(models) > 1 else models)
        for a, b in COMPARISONS
    ]
    for row, p in zip(comparisons, holm([c["p"] for c in comparisons]), strict=True):
        row["p_holm"] = round(p, 4)
        row["p"] = round(row["p"], 4)
    prices = json.loads((FINAL / "prices.json").read_text())
    return {
        "models": table,
        "pooled": pooled,
        "comparisons": comparisons,
        "provider_errors": {
            m: sum("error" in r and r["model"] == m for r in every) for m in models
        },
        "prices": prices,
    }


# --- tables in the documents ----------------------------------------------------------------------


def pct(value: float) -> str:
    return f"{100 * value:.1f}%"


def points(value: float) -> str:
    return f"{100 * value:+.1f}"


def main_table(r: dict[str, Any], lang: str) -> str:
    head = {
        "en": "| Tools | Model | Solved (95% CI) | Runs with a wrong write | Tool calls | "
        "Input tokens | Seconds, median |",
        "ru": "| Инструменты | Модель | Решено (95% ДИ) | Прогонов с неверной записью | "
        "Вызовов | Токенов входа | Секунд, медиана |",
    }[lang]
    names = {
        "en": TITLES,
        "ru": {
            "api": "Как в API, краткие описания",
            "api-described": "Как в API, хорошие описания",
            "task": "Под задачу",
        },
    }[lang]
    lines = [head, "|---|---|---|---|---|---|---|"]
    for toolset in TOOLSETS:
        for model, rows in r["models"].items():
            row = rows[toolset]
            low, high = row["solved_ci"]
            lines.append(
                f"| {names[toolset]} | `{model}` | **{pct(row['solved'])}** "
                f"({pct(low)} – {pct(high)}) | {pct(row['runs_with_wrong_writes'])} | "
                f"{row['tool_calls']:.1f} | {row['input_tokens']:,} | "
                f"{row['median_seconds']:.0f} |"
            )
    return "\n".join(lines)


def comparison_table(r: dict[str, Any], _: str) -> str:
    lines = [
        "| Comparison | Model | Difference, points (95% CI) | p, Holm | Tasks better / worse |",
        "|---|---|---|---|---|",
    ]
    for row in r["comparisons"]:
        low, high = row["ci"]
        lines.append(
            f"| {SHORT[row['toolset']]} vs {SHORT[row['against']]} | {row['scope']} | "
            f"{points(row['difference'])} ({points(low)} to {points(high)}) | "
            f"{row['p_holm']:.3f} | {row['tasks_better']} / {row['tasks_worse']} |"
        )
    return "\n".join(lines)


def economy_table(r: dict[str, Any], _: str) -> str:
    def change(cell: dict[str, Any]) -> str:
        low, high = cell["ci"]
        return (
            f"{100 * (cell['ratio'] - 1):+.0f}% ({100 * (low - 1):+.0f} to {100 * (high - 1):+.0f})"
        )

    lines = [
        "| Comparison | Model | Input tokens (95% CI) | Tool calls (95% CI) | Cost (95% CI) |",
        "|---|---|---|---|---|",
    ]
    for row in r["comparisons"]:
        cells = " | ".join(
            change(row["economy"][k]) for k in ("input_tokens", "tool_calls", "cost")
        )
        lines.append(
            f"| {SHORT[row['toolset']]} vs {SHORT[row['against']]} | {row['scope']} | {cells} |"
        )
    return "\n".join(lines)


def kind_table(r: dict[str, Any], _: str) -> str:
    lines = ["| Tools | Model | Simple | Multi-step | Traps |", "|---|---|---|---|---|"]
    for toolset in TOOLSETS:
        for model, rows in r["models"].items():
            kinds = rows[toolset]["solved_by_kind"]
            cells = " | ".join(pct(kinds[k]) for k in ("simple", "multi", "trap"))
            lines.append(f"| {TITLES[toolset]} | `{model}` | {cells} |")
    return "\n".join(lines)


def cost_table(r: dict[str, Any], _: str) -> str:
    unit = r["prices"]["currency"]
    lines = [
        f"| Tools | Model | Model calls | Input tokens | Output tokens | {unit} per 100 requests |",
        "|---|---|---|---|---|---|",
    ]
    for toolset in TOOLSETS:
        for model, rows in r["models"].items():
            row = rows[toolset]
            lines.append(
                f"| {TITLES[toolset]} | `{model}` | {row['model_calls']:.1f} | "
                f"{row['input_tokens']:,} | {row['output_tokens']:,} | {row['cost_per_100']:.2f} |"
            )
    return "\n".join(lines)


BLOCKS: dict[str, Callable[[dict[str, Any], str], str]] = {
    "main": main_table,
    "comparisons": comparison_table,
    "economy": economy_table,
    "kinds": kind_table,
    "costs": cost_table,
}
DOCUMENTS = (
    ("README.md", "en"),
    ("README.ru.md", "ru"),
    ("docs/EVALUATION.md", "en"),
    ("docs/CASE_STUDY.md", "en"),
    ("docs/CASE_STUDY.ru.md", "ru"),
)
# The body may be empty, and must not run over the end of its own block.
MARKER = re.compile(r"(<!-- table:(\w+) -->\n)(?:(?!<!--).*\n)*(<!-- /table -->)")


VALUE = re.compile(r"(<!--=([\w-]+)-->).*?(<!--/-->)")


def values(r: dict[str, Any]) -> dict[str, str]:
    """Numbers quoted in running text, by name. "Both models" weighs every run equally."""

    def less(cell: dict[str, Any]) -> str:
        return f"{100 * (1 - cell['ratio']):.0f}%"

    def less_range(cell: dict[str, Any]) -> str:
        low, high = cell["ci"]
        return f"{100 * (1 - high):.0f}–{100 * (1 - low):.0f}%"

    rows = {
        (row["toolset"], row["against"]): row
        for row in r["comparisons"]
        if row["scope"] == "both models"
    }
    shape, wording = rows["task", "api"], rows["api-described", "api"]
    low, high = shape["ci"]
    tokens = wording["economy"]["input_tokens"]
    spent = json.loads((ROOT / "eval/experiments/ledger.json").read_text())
    return {
        "api": pct(r["pooled"]["api"]["solved"]),
        "described": pct(r["pooled"]["api-described"]["solved"]),
        "task": pct(r["pooled"]["task"]["solved"]),
        "diff": points(shape["difference"]),
        "diff-ci": f"{points(low)} to {points(high)}",
        "tokens": less(shape["economy"]["input_tokens"]),
        "tokens-ci": less_range(shape["economy"]["input_tokens"]),
        "calls": less(shape["economy"]["tool_calls"]),
        "calls-ci": less_range(shape["economy"]["tool_calls"]),
        "described-tokens": f"{100 * (tokens['ratio'] - 1):.0f}%",
        "runs": str(sum(t["runs"] for m in r["models"].values() for t in m.values())),
        "spent": f"{sum(e['spent'] for e in spent.values()):.1f}",
    }


def render(text: str, results: dict[str, Any], lang: str) -> str:
    text = MARKER.sub(lambda m: m[1] + BLOCKS[m[2]](results, lang) + "\n" + m[3], text)
    known = values(results)
    return VALUE.sub(lambda m: m[1] + known[m[2]] + m[3], text)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    results = analyze()
    wanted = {RESULTS: json.dumps(results, indent=2, ensure_ascii=False) + "\n"}
    for name, lang in DOCUMENTS:
        path = ROOT / name
        if path.exists():
            wanted[path] = render(path.read_text(encoding="utf-8"), results, lang)
    stale = [
        path
        for path, text in wanted.items()
        if not path.exists() or path.read_text(encoding="utf-8") != text
    ]
    if check:
        for path in stale:
            print(f"differs from the committed runs: {path.relative_to(ROOT)}")
        print("published numbers match the runs" if not stale else "run eval.analyze")
        return 1 if stale else 0
    for path in stale:
        path.write_text(wanted[path], encoding="utf-8")
        print(f"updated {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
