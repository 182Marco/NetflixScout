"""Entry point: the web payload of a finished turn, plus `lists`.

The references come from the same call that wrote the answer (`TurnResult.item_refs`); this
module makes no LLM call, no network call and no search by title.
"""
from __future__ import annotations

import logging
from typing import Any

from result_sets import without_removed
from turn import TurnResult

from .hydrate.hydrate_lists import hydrate_lists
from .hydrate.index_steps import index_steps
from .schema.llm.lists_output import ListsOutput
from .hydrate.item_key import ref_key
from .schema.llm.list_ref import ListRef
from .select.scan_answer import scan_answer
from .select.select_refs import select_refs

logger = logging.getLogger("web_api.lists")
FOUND_TITLE = {"it": "Citati nella risposta", "en": "Mentioned in the answer", "de": "In der Antwort erwähnt"}


def _model_refs(turn: TurnResult) -> list[ListRef]:
    """The lists the model wrote; a malformed output is no reason to lose the cards the text itself justifies."""
    try:
        return ListsOutput.model_validate({"lists": turn.item_refs or []}).lists
    except ValueError:
        logger.warning("the lists written by the model are malformed: only the works named in the answer get a card")
        return []


def _build_lists(turn: TurnResult) -> list[dict[str, Any]]:
    if turn.blocked or not turn.answer:
        return []
    index = without_removed(index_steps(turn.steps), turn.result_sets)   # a work the user replaced out of a list never gets a card
    if not index:
        return []
    selected = select_refs(_model_refs(turn), turn.answer, index)
    # The model's lists give the themes; every other work of the results that the answer presents still gets its card.
    found = scan_answer(turn.answer, index, {ref_key(item) for web_list in selected for item in web_list.items})
    if found:
        kinds = {item.media_type for item in found}
        kind = "movies" if kinds == {"movie"} else "series" if kinds == {"tv"} else "mixed"
        title = FOUND_TITLE.get(turn.language, FOUND_TITLE["en"])
        selected = [*selected, ListRef(list_id="mentioned-in-the-answer", title=title, kind=kind, items=found)]
    return hydrate_lists(selected, index)


def attach_lists(payload: dict[str, Any], turn: TurnResult) -> dict[str, Any]:
    """`payload` is not changed (the answer stays as it is); `lists` is `[]` on any failure."""
    try:
        lists = _build_lists(turn)
    except Exception:
        logger.exception("the lists of the turn could not be built")
        lists = []
    return {**payload, "lists": lists}
