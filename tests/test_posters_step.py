"""The `posters` step: a work with no card is told with its reason, never silent."""
from __future__ import annotations

import logging

import app as app_module
from presenters.posters_view import posters_view
from presenters.terminal.renderer import STEP_RENDERERS
from presenters.web.payload import STEP_SERIALIZERS, serialize_step
from turn import STEP_POSTERS, TraceStep


def _step(*items):
    return TraceStep(kind=STEP_POSTERS, title="Locandine", data={"items": list(items)})


class _Recorder:
    def __init__(self):
        self.steps = []

    def step(self, step):
        self.steps.append(step)


def test_the_step_has_a_renderer_and_a_serializer_with_the_reason_in_the_turn_language() -> None:
    assert STEP_POSTERS in STEP_RENDERERS and STEP_POSTERS in STEP_SERIALIZERS
    step = _step({"title": "Heat", "year": 1995, "status": "skipped", "reason": "no_imdb_id"}, {"title": "X", "status": "skipped", "reason": "call_limit_reached"})
    payload = serialize_step(step, "it")
    assert payload["kind"] == "posters" and [i["reason"] for i in payload["items"]] == ["senza ID IMDb", "limite di chiamate raggiunto"]
    assert posters_view(step, "en").items[0].text() == "Heat (1995): no IMDb id"


def test_the_terminal_prints_the_rows(capsys) -> None:
    STEP_RENDERERS[STEP_POSTERS](_step({"title": "Heat", "year": 1995, "reason": "not_found"}), "en")
    assert "Heat (1995): not found on TMDb" in capsys.readouterr().out


def _decision(*rows):
    return {"final_lists": [], "calls": [{"tool": "cinema_sql", "arguments": {}, "result": {"metadata": {"tmdb_enrichment": {"candidates": list(rows)}}}}]}


def test_enrichment_failures_become_one_posters_step_on_the_web_only() -> None:
    rows = [{"rank": 1, "rag_title": "Heat", "rag_year": 1995, "status": "skipped", "reason": "call_limit_reached"},
            {"rank": 2, "rag_title": "Ok", "rag_year": 2000, "status": "matched"}]
    web, terminal = _Recorder(), _Recorder()
    app_module._resolve_title_refs({}, _decision(*rows), web, web=True)
    app_module._resolve_title_refs({}, _decision(*rows), terminal, web=False)
    assert [s.kind for s in web.steps] == ["posters"] and web.steps[0].data["items"] == [{"title": "Heat", "year": 1995, "status": "skipped", "reason": "call_limit_reached"}]
    assert terminal.steps == []


def test_nothing_unmatched_means_no_step() -> None:
    web = _Recorder()
    app_module._resolve_title_refs({}, _decision({"rank": 1, "rag_title": "Ok", "status": "matched"}), web, web=True)
    assert web.steps == []


def test_a_malformed_list_output_is_logged_and_the_text_still_gets_its_cards(caplog) -> None:
    from web_lists import attach_lists
    from web_lists_support import make_turn

    with caplog.at_level(logging.WARNING, logger="web_api.lists"):
        result = attach_lists({}, make_turn([{"list_id": "x"}]))
    assert result["lists"] and any("malformed" in r.message for r in caplog.records)
