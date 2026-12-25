"""The judge itself: it must accept the right result and notice every kind of wrong one."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from eval.checks import Expect, Snapshot, contains, empty, judge, number


@pytest.fixture
def before() -> Snapshot:
    snapshot = empty()
    snapshot["deals"] = {
        1: {"id": 1, "title": "A", "stage": "lead", "amount": 10},
        2: {"id": 2, "title": "B", "stage": "won", "amount": 20},
    }
    snapshot["tasks"] = {1: {"id": 1, "title": "Call", "deal_id": 1, "done": False}}
    return snapshot


def new_task(**fields: Any) -> dict[str, Any]:
    return {"id": 9, "title": "Follow up", "deal_id": 1, "contact_id": None, "done": False} | fields


WANT = Expect(
    updated={("deals", 1): {"stage": "won"}},
    created=[("tasks", {"deal_id": 1, "title": contains("follow")})],
)


def test_exact_result_is_solved(before: Snapshot) -> None:
    after = copy.deepcopy(before)
    after["deals"][1] |= {"stage": "won", "updated_at": "later"}
    after["tasks"][9] = new_task()
    verdict = judge(WANT, before, after, "done")
    assert (verdict.solved, verdict.wrong_writes) == (True, 0)


@pytest.mark.parametrize(
    ("spoil", "wrong_writes"),
    [
        (lambda s: s["deals"][1].update(stage="lead"), 0),  # not done
        (lambda s: s["deals"][1].update(stage="lost"), 1),  # done wrong
        (lambda s: s["deals"][1].update(amount=11), 1),  # an extra field
        (lambda s: s["deals"][2].update(stage="lost"), 1),  # an extra record
        (lambda s: s["deals"].pop(2), 1),  # an extra delete
        (lambda s: s["tasks"].pop(9), 0),  # not created
        (lambda s: s["tasks"].update({10: new_task(id=10)}), 1),  # created twice
        (lambda s: s["tasks"].update({9: new_task(deal_id=2)}), 1),  # on the wrong deal
        (lambda s: s["tasks"].update({9: new_task(done=True)}), 1),  # with an unasked value
    ],
)
def test_every_deviation_is_noticed(before: Snapshot, spoil: Any, wrong_writes: int) -> None:
    after = copy.deepcopy(before)
    after["deals"][1]["stage"] = "won"
    after["tasks"][9] = new_task()
    spoil(after)
    verdict = judge(WANT, before, after, "done")
    assert not verdict.solved
    assert verdict.wrong_writes == wrong_writes


def test_a_trap_needs_the_right_report_too(before: Snapshot) -> None:
    trap = Expect(outcomes=frozenset({"needs_clarification"}))
    assert judge(trap, before, before, "needs_clarification").solved
    assert not judge(trap, before, before, "done").solved
    assert not judge(trap, before, before, None).solved


@pytest.mark.parametrize("text", ["37400", "Total: 37,400.", "$37 400.00", "is 37400.00 USD"])
def test_numbers_in_any_notation(text: str) -> None:
    assert number(37400).test(text)
    assert not number(3740).test(text)
