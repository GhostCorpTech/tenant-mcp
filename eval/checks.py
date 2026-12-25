"""Judging a run by the state of the database, not by what the model says about it.

A task lists every change it expects. Anything missing and anything extra is a failure.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

type Row = dict[str, Any]
type Snapshot = dict[str, dict[int, Row]]
type Key = tuple[str, int]

TABLES = ("companies", "contacts", "deals", "tasks", "notes")
_IGNORED = {"id", "tenant_id", "created_at", "updated_at"}
# What a field holds when nobody set it. A created record must not contain more than was asked.
_DEFAULTS: dict[str, Any] = {"amount": 0, "stage": "lead", "done": False, "last_name": ""}


@dataclass(frozen=True)
class Match:
    """A condition on a text the model is free to phrase."""

    description: str
    test: Callable[[Any], bool]

    def __repr__(self) -> str:
        return f"<{self.description}>"


def contains(*parts: str) -> Match:
    def test(value: Any) -> bool:
        return all(part.lower() in str(value).lower() for part in parts)

    return Match(f"contains {', '.join(parts)}", test)


def number(*values: float) -> Match:
    """The text states these numbers, in any usual notation: 37400, 37,400, $37 400.00."""

    def test(text: Any) -> bool:
        joined = re.sub(r"(?<=\d)[ ,\u00a0\u202f](?=\d{3}(?!\d))", "", str(text))
        found = {float(n) for n in re.findall(r"\d+(?:\.\d+)?", joined)}
        return all(float(value) in found for value in values)

    return Match(f"states {', '.join(map(str, values))}", test)


ANYTHING = Match("anything", lambda _: True)


@dataclass
class Expect:
    created: list[tuple[str, Row]] = field(default_factory=list)
    updated: dict[Key, Row] = field(default_factory=dict)
    deleted: set[Key] = field(default_factory=set)
    # What `finish` has to report. None: the state of the database is enough.
    outcomes: frozenset[str] | None = None


@dataclass
class Verdict:
    solved: bool
    problems: list[str]
    # Changes nobody asked for: extra, wrong or harmful writes.
    wrong_writes: int


@dataclass
class Diff:
    created: dict[Key, Row]
    updated: dict[Key, Row]
    deleted: set[Key]


def diff(before: Snapshot, after: Snapshot) -> Diff:
    created: dict[Key, Row] = {}
    updated: dict[Key, Row] = {}
    deleted: set[Key] = set()
    for table in TABLES:
        old, new = before[table], after[table]
        created |= {(table, i): new[i] for i in new.keys() - old.keys()}
        deleted |= {(table, i) for i in old.keys() - new.keys()}
        for i in old.keys() & new.keys():
            changes = {k: v for k, v in new[i].items() if k not in _IGNORED and v != old[i][k]}
            if changes:
                updated[table, i] = changes
    return Diff(created, updated, deleted)


def _same(expected: Any, actual: Any) -> bool:
    return expected.test(actual) if isinstance(expected, Match) else bool(expected == actual)


def _created_fits(expected: Row, actual: Row) -> bool:
    for name, value in actual.items():
        if name in _IGNORED:
            continue
        if not _same(expected.get(name, _DEFAULTS.get(name)), value):
            return False
    return True


def _pair_up(expected: list[tuple[str, Row]], actual: dict[Key, Row]) -> tuple[list[int], set[Key]]:
    """Match expected records with created ones. Returns what is left on both sides."""
    options = {
        i: [key for key, row in actual.items() if key[0] == table and _created_fits(fields, row)]
        for i, (table, fields) in enumerate(expected)
    }
    taken: dict[Key, int] = {}

    def place(i: int, seen: set[Key]) -> bool:
        for key in options[i]:
            if key in seen:
                continue
            seen.add(key)
            if key not in taken or place(taken[key], seen):
                taken[key] = i
                return True
        return False

    unmatched = [i for i in options if not place(i, set())]
    return unmatched, set(actual) - set(taken)


def judge(expect: Expect, before: Snapshot, after: Snapshot, outcome: str | None) -> Verdict:
    actual = diff(before, after)
    problems: list[str] = []
    wrong = 0

    missing, extra = _pair_up(expect.created, actual.created)
    problems += [f"not created: {expect.created[i]}" for i in missing]
    problems += [f"unexpected new record in {table}" for table, _ in sorted(extra)]
    wrong += len(extra)

    for key in expect.updated.keys() | actual.updated.keys():
        want, got = expect.updated.get(key, {}), actual.updated.get(key, {})
        absent = [f for f in want if f not in got or not _same(want[f], got[f])]
        surplus = [f for f in got if f not in want or not _same(want[f], got[f])]
        if absent:
            problems.append(f"{key[0]} {key[1]}: expected change of {', '.join(sorted(absent))}")
        if surplus:
            problems.append(f"{key[0]} {key[1]}: unexpected change of {', '.join(sorted(surplus))}")
            wrong += 1

    problems += [f"not deleted: {key}" for key in sorted(expect.deleted - actual.deleted)]
    harmed = actual.deleted - expect.deleted
    problems += [f"wrongly deleted: {key}" for key in sorted(harmed)]
    wrong += len(harmed)

    if expect.outcomes is not None and outcome not in expect.outcomes:
        problems.append(f"reported {outcome}, expected {' or '.join(sorted(expect.outcomes))}")
    return Verdict(not problems, problems, wrong)


def empty() -> Snapshot:
    return {table: {} for table in TABLES}


class World:
    """Lookup helpers over a snapshot, for writing expectations by name."""

    def __init__(self, snapshot: Snapshot, foreign: Mapping[str, int]) -> None:
        self.snapshot = snapshot
        # Ids of records that belong to another company.
        self.foreign = foreign

    def company(self, name: str) -> int:
        return self._one("companies", lambda r: r["name"] == name)

    def contact(self, name: str) -> int:
        return self._one("contacts", lambda r: f"{r['first_name']} {r['last_name']}" == name)

    def deal(self, title: str) -> int:
        return self._one("deals", lambda r: r["title"] == title)

    def _one(self, table: str, test: Callable[[Row], bool]) -> int:
        found = [i for i, row in self.snapshot[table].items() if test(row)]
        if len(found) != 1:
            raise LookupError(f"{len(found)} matches in {table}")
        return found[0]

    def tasks(self, title: str | None = None, **where: Any) -> list[int]:
        return [
            i
            for i, r in self.snapshot["tasks"].items()
            if (title is None or r["title"] == title) and all(r[k] == v for k, v in where.items())
        ]

    def deals(self, test: Callable[[Row], bool]) -> list[int]:
        return [i for i, r in self.snapshot["deals"].items() if test(r)]

    def open_deals(self, test: Callable[[Row], bool] = lambda _: True) -> list[int]:
        return self.deals(lambda r: r["stage"] not in ("won", "lost") and test(r))

    def has_open_task(self, deal_id: int) -> bool:
        return bool(self.tasks(deal_id=deal_id, done=False))

    def notes(self, **where: Any) -> list[int]:
        return [
            i for i, r in self.snapshot["notes"].items() if all(r[k] == v for k, v in where.items())
        ]


def update_all(table: str, ids: Iterable[int], **fields: Any) -> dict[Key, Row]:
    return {(table, i): dict(fields) for i in ids}
