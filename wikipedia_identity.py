"""Reuse of an identity the local database already resolved for a Wikipedia step (pure functions).

When `cinema_sql` identified a work earlier in the turn and recorded its Italian Wikipedia page
(`wikipedia_it`), the Wikipedia step opens that page directly instead of searching free text on the
English edition for a title that is Italian. Only the planner's own `page`/`language`/`year` that are
still empty are filled; nothing is invented: the values are the ones the database holds.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

WIKIPEDIA_TOOL = "wikipedia_search"
_CINEMA_STEP = "cinema_sql_calls"


def _norm(text: Any) -> str:
    folded = unicodedata.normalize("NFKD", str(text or "").casefold())
    kept = "".join(c if c.isalnum() else " " for c in folded if not unicodedata.combining(c))
    return " ".join(kept.split())


def _subjects(calls: list[Any]) -> list[dict[str, Any]]:
    found = []
    for call in calls:
        for step in (getattr(call, "result", None) or {}).get("trace") or []:
            subject = (step.get("data") or {}).get("subject") if step.get("kind") == _CINEMA_STEP else None
            if subject and subject.get("wikipedia_it") and subject.get("kind") != "person":
                found.append(subject)
    return found


def with_known_identity(arguments: dict[str, Any], calls: list[Any]) -> dict[str, Any]:
    """`arguments` with `page`, `language` and `year` taken from the database identity of the same topic."""
    if arguments.get("page"):
        return arguments
    topic = _norm(re.sub(r"\s*\((?:1[89]|20)\d{2}\)\s*$", "", str(arguments.get("topic") or "")))
    if not topic:
        return arguments
    for subject in _subjects(calls):
        if topic in (_norm(subject.get("title")), _norm(subject.get("original_title"))):
            update: dict[str, Any] = {"page": str(subject["wikipedia_it"]).replace("_", " "), "language": "it"}
            if arguments.get("year") is None and subject.get("year"):
                update["year"] = subject["year"]
            return {**arguments, **update}
    return arguments
