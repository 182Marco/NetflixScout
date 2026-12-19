"""Runs a ValidatedQuery on a GuardedConnection with a deadline, row and size caps and a plan check."""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from .connection import GuardedConnection
from .errors import SqlExecutionFailed, SqlPlanRejected, SqlTimeout
from .policy import Policy
from .validator import ValidatedQuery


@dataclass(frozen=True)
class QueryResult:
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    truncated: bool
    truncated_reason: str | None  # "rows" | "size" | None
    elapsed_ms: int
    sql: str
    params: tuple[Any, ...]
    views: tuple[str, ...]


_AGGREGATING = re.compile(r"\b(GROUP\s+BY|HAVING)\b", re.IGNORECASE)


def deadline_ms(sql: str, limits: Any) -> int:
    """The plain deadline, or the longer analytic one for a statement that groups or filters on an aggregate (a count of credits per work reads the whole table)."""
    return max(limits.timeout_ms, limits.analytic_timeout_ms) if _AGGREGATING.search(sql) else limits.timeout_ms


def execute(guarded: GuardedConnection, query: ValidatedQuery) -> QueryResult:
    policy, conn = guarded.policy, guarded.conn
    limits = policy.limits
    started = time.monotonic()
    deadline = deadline_ms(query.sql, limits)
    timer = guarded.arm(deadline)
    try:
        if policy.large_tables:
            _check_plan(conn, query, policy)
        cursor = conn.execute(query.sql, query.params)
        fetched = cursor.fetchmany(query.limit + 1)
        columns = tuple(d[0] for d in cursor.description or ())
    except sqlite3.OperationalError as exc:
        if "interrupt" in str(exc).lower():
            raise SqlTimeout(f"The query exceeded {deadline} ms.") from None
        raise SqlExecutionFailed(diagnose(exc)) from None
    except sqlite3.DatabaseError:
        # Includes authorizer denials ("not authorized"): the engine's text is never shown.
        raise SqlExecutionFailed("The database refused the query.") from None
    finally:
        timer.cancel()
        guarded.disarm()
    if conn.total_changes != 0:  # cannot happen on a read-only connection; asserted as a last line of defence
        raise SqlExecutionFailed("The connection reported a change.")
    truncated, reason = len(fetched) > query.limit, "rows" if len(fetched) > query.limit else None
    rows, size = [], 0
    for row in fetched[: query.limit]:
        clipped = tuple(_clip(v, limits.max_cell_chars) for v in row)
        size += sum(len(str(v)) for v in clipped)
        if size > limits.max_result_chars:
            truncated, reason = True, "size"
            break
        rows.append(clipped)
    return QueryResult(columns, tuple(rows), truncated, reason, int((time.monotonic() - started) * 1000),
                       query.sql, query.params, query.views)


def diagnose(exc: sqlite3.OperationalError) -> str:
    """A clean reason for a refused statement, so the planner can correct it: only the engine messages that name something the
    MODEL itself wrote (an unknown column, table or function, an ambiguous column) are passed on; anything else stays generic."""
    text = " ".join(str(exc).split())
    if text.lower().startswith(("no such column", "no such table", "no such function", "ambiguous column name")):
        return f"The database refused the query: {text[:120]}. Use only the columns listed for each view (alias every table and qualify the columns)."
    if "not authorized" in text.lower():
        return "The database refused the query: it reads something outside the approved views."
    return "The database refused the query."


def _clip(value: Any, max_chars: int) -> Any:
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if isinstance(value, str) and len(value) > max_chars:
        return value[:max_chars] + "…"
    return value


def _check_plan(conn: sqlite3.Connection, query: ValidatedQuery, policy: Policy) -> None:
    """Refuse a statement that scans a large base table in full TWICE or more (a join or a correlated subquery without
    an index re-reads the table per outer row: quadratic work). One bounded or linear scan is fine; the deadline covers
    the rest. Plans always use base-table names, never the views'."""
    try:
        plan = [str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + query.sql, query.params).fetchall()]
    except sqlite3.DatabaseError:
        raise SqlExecutionFailed("The database refused the query.") from None
    large = {t.casefold() for t in policy.large_tables}
    scans = 0
    for line in plan:
        parts = line.split()
        if len(parts) > 1 and parts[0] == "SCAN" and parts[1].casefold() in large:
            scans += 1
    if scans >= 2:
        raise SqlPlanRejected("The query would scan a large table more than once; join on indexed columns or filter first.")
