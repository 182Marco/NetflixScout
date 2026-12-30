"""What `cinema_sql` does about a list of works, and about awards it does not have (pure functions, no I/O).

`confine`: a step that looks across the catalogue, asked about a list, becomes steps on the works of the list. `awards_fallback`: works whose awards the
database does not give are read on Wikipedia, the one other source of awards. Both return steps as data: the orchestrator runs them.
"""
from __future__ import annotations

from math import ceil
from typing import Any

from turn import split_title

from .constants import COMPARE_MAX_TITLES, COMPARE_MIN_TITLES
from .reliability import AWARD_WORDS

# Operations that answer about the whole catalogue when they name no work. Free `sql` has no equivalent on a list.
CATALOGUE_WIDE = frozenset({"awards_ranking", "awards", "ratings"})
_NAMES_A_SUBJECT = ("title", "titles", "work_id", "imdb_id", "tmdb_id", "wikidata_id", "person", "person_id")
AWARDS_PAGE_TOOL = "wikipedia_search"


def _titled(work: dict[str, Any]) -> str:
    return work["title"] + (f" ({work['year']})" if work.get("year") else "")


def confine(arguments: dict[str, Any], works: list[dict[str, Any]], *, can_compare: bool) -> list[dict[str, Any]]:
    """Arguments of the `cinema_sql` steps that cover ALL `works` instead of a catalogue-wide step; empty when the step has no equivalent. `compare` in
    groups of its own size limits when offered and no single award is asked (it counts all of them), else one `awards`/`ratings` step per work."""
    operation = arguments.get("operation")
    if operation not in CATALOGUE_WIDE or any(arguments.get(k) for k in _NAMES_A_SUBJECT) or not works:
        return []
    if can_compare and len(works) >= COMPARE_MIN_TITLES and not arguments.get("award"):
        groups = ceil(len(works) / COMPARE_MAX_TITLES)
        return [{"operation": "compare", "titles": [_titled(w) for w in works[i::groups]]} for i in range(groups)]
    per_work = "ratings" if operation == "ratings" else "awards"
    narrow = {k: arguments[k] for k in ("award", "outcome") if per_work == "awards" and arguments.get(k)}
    return [{"operation": per_work, **{k: v for k, v in w.items() if v is not None}, **narrow} for w in works]


def _awards_page(title: str, year: int | None) -> dict[str, Any]:
    """One Wikipedia read of a work's awards. Italian edition: the titles of the lists are the Italian ones."""
    arguments = {"topic": title, "kind": "film", "language": "it", "depth": "sections", "keywords": ["premi", "riconoscimenti"]}
    return {"tool": AWARDS_PAGE_TOOL, "arguments": {**arguments, **({"year": year} if year else {})}}


def awards_fallback(arguments: dict[str, Any], query: str, body: dict[str, Any]) -> list[dict[str, Any]]:
    """The Wikipedia reads for the works whose awards this result does not give (`body` = `metadata.cinema_db`). `awards` on a work: nothing recorded or the
    step failed. `compare`, only when the request is about awards: the works with none recorded, not identified, or all of them if the step failed. An
    ambiguous title is for the user to settle, and a refused request (`invalid_request`) is for the planner to correct."""
    operation, status = arguments.get("operation"), body.get("status")
    if body.get("error") == "invalid_request":
        return []
    if operation == "awards":
        asked = [arguments["title"]] if arguments.get("title") and status not in {"ok", "ambiguous"} else []
    elif operation == "compare" and AWARD_WORDS.search(query or ""):
        if status == "error":
            asked = list(arguments.get("titles") or [])
        else:
            asked = [w["requested"] for w in body.get("works") or [] if not w.get("awards_won")]
            asked += [u["requested"] for u in body.get("unresolved") or [] if u.get("status") != "ambiguous"]
    else:
        return []
    steps = []
    for text in asked:
        name, year = split_title(text)
        steps.append(_awards_page(name, year or arguments.get("year")))
    return steps
