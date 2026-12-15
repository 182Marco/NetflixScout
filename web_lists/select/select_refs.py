"""Which references are accepted: only those the answer really presents.

A reference passes only if all hold: its key is in the index (a result of this turn's tools),
its `quote` is in the answer, the quote names the resource (title, original title; for a
video also its id), and no negation or comparison cue comes before that name in its own clause
(`mentions.negated`: «Se non l'hai visto, X» passes, «Non ti consiglio X» does not). Same-title
records of the turn need their year right after the name. Each resource appears once in the turn.
The text checks are a guard, not proof: they do not understand meaning, so a comparison
without a cue word passes and a recommendation with "non" before the title is dropped.
"""
from __future__ import annotations

import re
from typing import Any

from ..hydrate.item_key import ref_key
from ..schema.llm.list_ref import ItemRef, ListRef
from .mentions import CUES, fold, name_forms, presenting_mention, shares_title


def _find(haystack: str, needle: str) -> int:
    """Position of `needle` as whole words in `haystack` (both folded), or -1."""
    return f" {haystack} ".find(f" {needle} ") if needle else -1


def _norm(text: str) -> str:
    return " ".join(fold(text).split())


def _quote_span(folded: str, quote: str) -> tuple[int, int] | None:
    """Where the quote sits in the folded answer (whole words), or None."""
    tokens = _norm(quote).split()
    if not tokens:
        return None
    match = re.search(r"(?<!\w)" + r"\s+".join(re.escape(t) for t in tokens) + r"(?!\w)", folded)
    return (match.start(), match.end()) if match else None


def _accepted(ref: ItemRef, answer: str, index: dict[str, dict[str, Any]]) -> bool:
    key = ref_key(ref)
    record = index.get(key)
    if record is None:
        return False
    folded = fold(answer)
    span = _quote_span(folded, ref.quote)
    if span is None:
        return False
    if ref.source == "youtube":
        return _accepted_video(ref, record, folded, answer, span)
    # The quote must name the resource where the answer presents it; same-title records of the turn need their year after the name.
    needs_year = shares_title(key, record, index)
    return presenting_mention(answer, folded, record, start=span[0], end=span[1], needs_year=needs_year, anchored=True) is not None


def _accepted_video(ref: ItemRef, record: dict[str, Any], folded: str, answer: str, span: tuple[int, int]) -> bool:
    # What precedes the first mention of the video: its title, or its id inside the quote.
    quote = _norm(ref.quote)
    prefixes = [quote[:pos] for pos in (_find(quote, name) for name in name_forms(record)) if pos >= 0]
    if ref.video_id in ref.quote:
        prefixes.append(_norm(ref.quote[: ref.quote.index(ref.video_id)]))
    if not prefixes:
        return False
    return not any(_find(min(prefixes, key=len), cue) >= 0 for cue in CUES)


def select_refs(lists: list[ListRef], answer: str, index: dict[str, dict[str, Any]]) -> list[ListRef]:
    seen: set[str] = set()
    selected = []
    for web_list in lists:
        kept = []
        for ref in web_list.items:
            key = ref_key(ref)
            if key not in seen and _accepted(ref, answer, index):
                seen.add(key)
                kept.append(ref)
        if kept:
            selected.append(web_list.model_copy(update={"items": kept}))
    return selected
