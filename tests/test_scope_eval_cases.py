"""Offline part of the scope evaluation (`web_api/harness/scope_eval.py`): the case list is sound and the checker applies the SELECT / EXTEND / SEED rules."""
from __future__ import annotations

from result_sets import SCOPE_RULE
from web_api.harness import scope_eval as ev


def test_the_case_list_is_sound():
    questions = [(c.question, c.list_name) for c in ev.CASES]
    assert len(questions) == len(set(questions))
    assert {c.kind for c in ev.CASES} == {ev.SELECT, ev.EXTEND, ev.SEED} and {c.list_name for c in ev.CASES} <= set(ev.LISTS)
    assert sum(c.kind == ev.SELECT for c in ev.CASES) >= 15 and sum(c.kind == ev.EXTEND for c in ev.CASES) >= 15


def test_the_checker_accepts_only_the_right_mode_for_each_kind():
    queue = ev.LISTS["gangster"][0]
    strict = {"mode": "strict_subset", "set_id": "T1.1"}
    seed = {"mode": "seed_expansion", "set_id": "T1.1"}
    select, extend, seeded = ev.Case("q", ev.SELECT), ev.Case("q", ev.EXTEND), ev.Case("q", ev.SEED)
    assert ev.check(select, strict, queue)[0] and not ev.check(select, None, queue)[0] and not ev.check(select, seed, queue)[0]
    assert ev.check(extend, None, queue)[0] and ev.check(extend, seed, queue)[0] and not ev.check(extend, strict, queue)[0]
    assert ev.check(seeded, seed, queue)[0] and not ev.check(seeded, strict, queue)[0] and not ev.check(seeded, None, queue)[0]
    assert not ev.check(select, {"mode": "strict_subset", "set_id": "T7.7"}, queue)[0]  # a rejected scope counts as none


def test_the_rule_tells_the_three_situations_apart():
    for needle in ("strict_subset", "seed_expansion", "NESSUNO scope", "COMPLETO"):
        assert needle in SCOPE_RULE
