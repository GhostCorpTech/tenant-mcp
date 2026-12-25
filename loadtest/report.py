"""Tables for the documents from loadtest/results. `--check` fails if a document is out of date."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
RESULTS = Path(__file__).parent / "results"
MARKER = re.compile(r"(<!-- load:(\w+) -->\n)(?:(?!<!--).*\n)*(<!-- /load -->)")
DOCUMENTS = ("README.md", "README.ru.md", "docs/EVALUATION.md")


def _read(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((RESULTS / name).read_text())
    return data


def latency() -> str:
    by_replicas = {n: _read(f"latency-{n}.json")["rates"] for n in (1, 3)}
    rates = sorted({row["rps"] for rows in by_replicas.values() for row in rows})
    lines = [
        "| Requests per second | 1 replica: p50 / p95, ms | 3 replicas: p50 / p95, ms | Failed |",
        "|---|---|---|---|",
    ]
    for rate in rates:
        cells, failed = [], 0
        for rows in by_replicas.values():
            row = next((r for r in rows if r["rps"] == rate), None)
            cells.append(f"{row['p50_ms']:.0f} / {row['p95_ms']:.0f}" if row else "not measured")
            failed += row["failed"] if row else 0
        lines.append(f"| {rate} | {cells[0]} | {cells[1]} | {failed} |")
    return "\n".join(lines)


def kill() -> str:
    r = _read("kill-80.json")
    writes = r["writes"]
    return "\n".join(
        [
            "| One of three replicas killed at 80 requests per second | |",
            "|---|---|",
            f"| Requests, failed | {r['all']['requests']}, {r['all']['failed']} |",
            f"| p95 in the 3 seconds after the kill | "
            f"{r['three_seconds_after_the_kill']['p95_ms']:.0f} ms |",
            f"| Writes acknowledged / stored / stored twice | {writes['acknowledged']} / "
            f"{writes['stored']} / {writes['stored_more_than_once']} |",
        ]
    )


def lost() -> str:
    r = _read("lost-answers.json")
    n = r["writes_per_case"]
    names = {
        "same_key": "Client repeats its idempotency key",
        "no_key": "Client sends no key, the server recognises the repeat",
        "new_key_each_time": "Control: a new key every time, nothing to recognise",
    }
    lines = [
        f"| {n} writes, every answer lost, every request sent twice | Duplicates |",
        "|---|---|",
    ]
    lines += [f"| {title} | {r[case]['duplicates']} |" for case, title in names.items()]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    tables = {"latency": latency(), "kill": kill(), "lost": lost()}
    stale = False
    for name in DOCUMENTS:
        path = ROOT / name
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        wanted = MARKER.sub(lambda m: m[1] + tables[m[2]] + "\n" + m[3], text)
        if wanted != text:
            stale = True
            print(f"{'differs from' if check else 'updated from'} the results: {name}")
            if not check:
                path.write_text(wanted, encoding="utf-8")
    return 1 if check and stale else 0


if __name__ == "__main__":
    sys.exit(main())
