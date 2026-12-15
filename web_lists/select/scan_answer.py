"""The cards that do not depend on the model: the works of this turn's results that the answer names.

The model's `lists` give themes and reasons; whether a card exists is decided here, from the text the
user reads. Only records of the index (results of this turn's tools) are looked for, never a title
from outside them. A one-word title that is also an ordinary word («Her», «It», «Noi», «Lei») needs
a signal in the text (bold/quotes, the year after it, the head of a list entry).
"""
from __future__ import annotations

from typing import Any

from ..schema.llm.list_ref import ItemRef, TmdbRef
from .mentions import fold, presenting_mention, shares_title

MAX_SCANNED = 12


def scan_answer(answer: str, index: dict[str, dict[str, Any]], skip: set[str]) -> list[ItemRef]:
    """TMDb references for the records the answer presents and the model did not list, in the order of the text."""
    folded = fold(answer)
    hits: list[tuple[int, str]] = []
    for key, record in index.items():
        if key in skip or record.get("source") != "tmdb":
            continue
        pos = presenting_mention(answer, folded, record, needs_year=shares_title(key, record, index))
        if pos is not None:
            hits.append((pos, key))
    refs: list[ItemRef] = []
    for pos, key in sorted(hits)[:MAX_SCANNED]:
        record = index[key]
        refs.append(TmdbRef(source="tmdb", media_type=record["media_type"], id=record["id"], quote=_line_of(answer, pos), reason=""))
    return refs


def _line_of(answer: str, pos: int) -> str:
    start = answer.rfind("\n", 0, pos) + 1
    end = answer.find("\n", pos)
    return answer[start: len(answer) if end < 0 else end].strip()
