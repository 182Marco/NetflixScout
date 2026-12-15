from __future__ import annotations

import ast
from pathlib import Path

from presenters.web.payload import to_payload
from web_lists import attach_lists
from web_lists_support import MOVIE_REF, TV_REF, VIDEO_REF, make_turn, raw_list

ROOT = Path(__file__).resolve().parents[2]


def test_lists_are_added_and_the_rest_of_the_payload_is_unchanged() -> None:
    turn = make_turn()
    payload = to_payload(turn)
    result = attach_lists(payload, turn)
    assert {key: value for key, value in result.items() if key != "lists"} == payload
    assert [item["media_type"] for item in result["lists"][0]["items"]] == ["movie", "tv", "video"]
    assert "lists" not in payload


def test_resources_not_cited_in_the_answer_never_enter_the_lists() -> None:
    answer = "Ti consiglio Breaking Bad: la serie sulla chimica."
    turn = make_turn(answer=answer)  # the index also holds Interstellar and the video
    (web_list,) = attach_lists({}, turn)["lists"]
    assert [item["id"] for item in web_list["items"]] == [1396]


def test_resource_cited_without_a_reference_still_gets_its_card() -> None:
    """The card does not depend on the model: a work of the results that the answer presents is shown even if the model forgot it."""
    turn = make_turn([raw_list(TV_REF)])
    lists = attach_lists({}, turn)["lists"]
    assert [item["id"] for item in lists[0]["items"]] == [1396]
    assert lists[1]["list_id"] == "mentioned-in-the-answer" and lists[1]["title"] == "Citati nella risposta"
    assert [item["id"] for item in lists[1]["items"]] == [157336]  # the video is never found by title, only the model lists videos


def test_no_refs_still_gives_the_cards_the_text_justifies() -> None:
    (web_list,) = attach_lists({}, make_turn([]))["lists"]
    assert [item["id"] for item in web_list["items"]] == [157336, 1396] and web_list["kind"] == "mixed"
    assert attach_lists({}, make_turn([], answer="Nessun titolo qui."))["lists"] == []


def test_blocked_turn_or_no_results_give_empty_lists() -> None:
    assert attach_lists({}, make_turn(blocked=True))["lists"] == []
    assert attach_lists({}, make_turn(steps=[]))["lists"] == []


def test_malformed_refs_do_not_cost_the_cards_of_the_text() -> None:
    for refs in ([{"list_id": "x"}], [raw_list({**MOVIE_REF, "extra": 1})]):
        result = attach_lists({"answer": "a"}, make_turn(refs))
        assert result["answer"] == "a"
        assert [i["id"] for i in result["lists"][0]["items"]] == [157336, 1396]


def test_an_internal_error_is_contained(monkeypatch) -> None:
    import sys

    # `web_lists.attach_lists` as an attribute is the function; the module is in sys.modules.
    monkeypatch.setattr(sys.modules["web_lists.attach_lists"], "index_steps", lambda steps: 1 / 0)
    assert attach_lists({"answer": "a"}, make_turn()) == {"answer": "a", "lists": []}


def test_no_network_or_llm_client_is_reachable_from_web_lists() -> None:
    banned = ("openai", "urllib.request", "requests", "httpx", "http.client", "socket", "tool", "tmdb", "youtube")
    for path in (ROOT / "web_lists").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            assert not any(name == b or name.startswith(b + ".") for name in names for b in banned), path


def test_the_core_and_the_terminal_do_not_import_web_lists() -> None:
    files = [ROOT / "app.py", ROOT / "orchestrator.py", ROOT / "turn.py", *(ROOT / "presenters").rglob("*.py")]
    for path in files:
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [getattr(node, "module", "") or ""]
            assert not any(name.split(".")[0] == "web_lists" for name in names), path
