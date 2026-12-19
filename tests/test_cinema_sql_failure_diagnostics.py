"""A failed free SQL statement tells the planner why and offers ONE correction or decomposition (no silent give-up)."""
from __future__ import annotations

import sqlite3

from presenters.story_view import REASONS, _reason_text
from tool.cinema_db.executor import diagnose
from tool.cinema_db.tool import SQL_RETRY_ERRORS, _failure


def test_diagnose_names_only_what_the_model_wrote():
    assert "no such column: x.birth_count" in diagnose(sqlite3.OperationalError("no such column: x.birth_count"))
    assert "fts5" not in diagnose(sqlite3.OperationalError('fts5: syntax error near "and"')).lower()
    assert diagnose(sqlite3.OperationalError("something internal /secret/path")) == "The database refused the query."
    assert "outside the approved views" in diagnose(sqlite3.OperationalError("not authorized"))


def test_a_rejected_or_failed_statement_offers_one_retry_with_the_reason():
    for code in ("rejected:too_many_joins", "execution_failed", "timeout", "plan_rejected"):
        result = _failure("q", code, operation="sql", message="At most 4 joins are allowed.")
        follow_up = result["follow_up"] if "follow_up" in result else next(v for k, v in result.items() if isinstance(v, dict) and v.get("available"))
        assert follow_up["available"] and code in follow_up["reasons"]
        assert "ONCE" in follow_up["summary"] and "decompose" in follow_up["summary"]
    assert {"execution_failed", "plan_rejected", "timeout"} == SQL_RETRY_ERRORS


def test_the_story_words_a_rejected_statement_in_every_language():
    for language in ("it", "en", "de"):
        table = REASONS[language]
        assert _reason_text(table, "rejected:too_many_joins") == table["rejected"] != table["default"]
        assert _reason_text(table, "execution_failed") == table["execution_failed"]


def test_a_column_the_views_do_not_have_is_named_in_the_rejection():
    import pytest

    from tool.cinema_db.errors import SqlRejected
    from tool.cinema_db.validator import validate
    from tool.cinema_db.versions import policy_for_version

    policy = policy_for_version(4)
    with pytest.raises(SqlRejected) as caught:
        validate("SELECT p.birth_count FROM v_person p LIMIT 3", [], policy)
    assert "birth_count" in str(caught.value) and caught.value.code == "column_not_allowed"


def test_a_statement_that_timed_out_is_not_run_again_in_the_same_turn(monkeypatch):
    from tool.cinema_db.errors import SqlTimeout
    from tool.cinema_db.session import RepeatedFailure, Session, TurnBudget
    from tool.cinema_db import session as S

    class _Policy:
        pass

    class _Guarded:
        policy = _Policy()

    class _Checked:
        sql, params = "SELECT 1", ()

    calls = []
    monkeypatch.setattr(S, "validate", lambda sql, params, policy: _Checked())
    def boom(g, q):
        calls.append(1)
        raise SqlTimeout("slow")
    monkeypatch.setattr(S, "execute", boom)
    session = Session(_Guarded(), TurnBudget(10))
    for _ in range(2):
        try:
            session.query("SELECT 1")
        except (SqlTimeout, RepeatedFailure) as exc:
            last = exc
    assert isinstance(last, RepeatedFailure) and len(calls) == 1 and session.budget.used == 1


def test_aggregating_statements_get_the_analytic_deadline():
    from tool.cinema_db.executor import deadline_ms
    from tool.cinema_db.settings import QueryLimits

    limits = QueryLimits()
    assert deadline_ms("SELECT work_id FROM v_credit GROUP BY work_id HAVING COUNT(*) = 2", limits) == limits.analytic_timeout_ms
    assert deadline_ms("SELECT title FROM v_work LIMIT 5", limits) == limits.timeout_ms


def test_after_three_failed_statements_the_session_refuses_more(monkeypatch):
    from tool.cinema_db import session as S
    from tool.cinema_db.errors import SqlRejected
    from tool.cinema_db.session import FailureLimit, Session, TurnBudget

    class _Guarded:
        policy = object()

    def refuse(sql, params, policy):
        raise SqlRejected("no", code="too_many_joins")

    monkeypatch.setattr(S, "validate", refuse)
    session = Session(_Guarded(), TurnBudget(10))
    seen = []
    for i in range(4):
        try:
            session.query(f"SELECT {i}")
        except (SqlRejected, FailureLimit) as exc:
            seen.append(type(exc).__name__)
    assert seen == ["SqlRejected"] * 3 + ["FailureLimit"]
