"""What `cinema_sql` does about a list of works (pure functions, no I/O).

`confine`: a step that looks across the catalogue, asked about a list, becomes steps on the works of the list. It returns arguments as data: the
orchestrator runs them.
"""
from __future__ import annotations

from math import ceil
from typing import Any

from .constants import COMPARE_MAX_TITLES, COMPARE_MIN_TITLES

# Operations that answer about the whole catalogue when they name no work. Free `sql` has no equivalent on a list.
CATALOGUE_WIDE = frozenset({"awards_ranking", "awards", "ratings"})
_NAMES_A_SUBJECT = ("title", "titles", "work_id", "imdb_id", "tmdb_id", "wikidata_id", "person", "person_id")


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
