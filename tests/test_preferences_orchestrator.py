"""Where the settings reach the prompts: the planner and the final answer, nowhere else (fake client)."""
from __future__ import annotations

import json

from preferences import build_prompt_parts, defaults, resolve_preferences
from stream_support import reply

from orchestrator import LLMOrchestrator

PLAN = json.dumps({"standalone_query": "q", "tool_name": "tmdb_search", "arguments": {}, "confidence": 0.9})
FINAL_INSTRUCTIONS = "REGOLE FINALI BASE."


class ScriptedClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.responses = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return reply(PLAN if not kwargs.get("stream") else "Risposta finale.", kwargs)


class Tool:
    name = "tmdb_search"
    description = "fake"
    input_schema: dict = {}

    def run(self, *, query, params=None, conversation_history=None):
        return {"query": query, "chunks": [{"title": "X"}], "metadata": {}, "trace": []}


def _orchestrator(client: ScriptedClient) -> LLMOrchestrator:
    config = {"orchestrator": {"fallback_tool": "tmdb_search", "final_instructions": FINAL_INSTRUCTIONS}}
    return LLMOrchestrator(config=config, tools=[Tool()], client=client)


def _run(**kwargs) -> ScriptedClient:
    client = ScriptedClient()
    _orchestrator(client).run(query="q", conversation_history=[], **kwargs)
    return client


def test_without_parts_every_prompt_is_the_legacy_one() -> None:
    client = _run()

    assert all("Preferenze dell'utente" not in c["instructions"] for c in client.calls)
    assert all("Impostazioni dell'utente" not in c["instructions"] for c in client.calls)
    assert client.calls[-1]["instructions"] == FINAL_INSTRUCTIONS


def test_parts_reach_the_planner_and_the_final_answer_and_only_those() -> None:
    parts = build_prompt_parts(resolve_preferences({"response_tone": "Homie", "preferred_sources": "reviews"}).preferences)
    client = _run(prompt_parts=parts)
    planner, answer = client.calls[0]["instructions"], client.calls[-1]["instructions"]

    assert planner.rstrip().endswith(parts["planner"]) and parts["answer"] not in planner
    assert answer == f"{FINAL_INSTRUCTIONS} {parts['answer']}" and parts["planner"] not in answer
    assert len(client.calls) == len(_run().calls)  # a setting never adds an LLM call


def test_two_turns_with_different_settings_do_not_accumulate() -> None:
    client = ScriptedClient()
    orchestrator = _orchestrator(client)
    first = build_prompt_parts(resolve_preferences({"response_tone": "Homie"}).preferences)
    second = build_prompt_parts(defaults())

    orchestrator.run(query="q", conversation_history=[], prompt_parts=first)
    orchestrator.run(query="q", conversation_history=[], prompt_parts=second)
    last_answer = client.calls[-1]["instructions"]

    assert second["answer"] in last_answer and "Tono Homie" not in last_answer
    assert last_answer.count("Impostazioni dell'utente per QUESTO turno") == 1


def test_the_web_format_instructions_come_after_the_settings() -> None:
    client = ScriptedClient()
    parts = build_prompt_parts(defaults())
    final_output = {"text_format": {"type": "json_schema", "name": "x", "schema": {}, "strict": True}, "instructions": "WEBFORMAT"}

    _orchestrator(client).run(query="q", conversation_history=[], prompt_parts=parts, final_output=final_output)

    answer = client.calls[-1]["instructions"]
    assert answer.index(parts["answer"]) < answer.index("WEBFORMAT")


def test_result_sets_reach_every_planner_prompt_and_without_them_the_prompt_is_unchanged() -> None:
    from result_sets import extract_result_sets

    sets = extract_result_sets([{"tool": "cinema_sql", "arguments": {"operation": "awards_ranking", "original_language": "de"},
                                 "result": {"metadata": {"cinema_db": {"status": "ok", "ranking": [{"work_id": 7, "title": "Lola corre", "year": 1998}]}}}}])
    base, with_sets = _run(), _run(result_sets=sets)

    assert [c["instructions"] for c in _run(result_sets=[]).calls] == [c["instructions"] for c in base.calls]
    assert all("Lists the user was shown" not in c["instructions"] for c in base.calls)
    planner = with_sets.calls[0]["instructions"]
    assert "[T1.1] movie from cinema_sql/awards_ranking; original_language=de" in planner and "{work_id=7}" in planner
    assert with_sets.calls[-1]["instructions"] == base.calls[-1]["instructions"]  # the final answer prompt does not change
    assert len(with_sets.calls) == len(base.calls)


def _scoped_client(scope):
    class Client(ScriptedClient):
        def create(self, **kwargs):
            self.calls.append(kwargs)
            plan = json.dumps({"standalone_query": "q", "tool_name": "tmdb_search", "arguments": {}, "confidence": 0.9, **({"scope": scope} if scope else {})})
            return reply(plan if not kwargs.get("stream") else "Risposta finale.", kwargs)
    return Client()


def test_the_planner_scope_is_validated_against_the_queue_and_returned_in_the_decision() -> None:
    from result_sets import extract_result_sets
    sets = extract_result_sets([{"tool": "cinema_sql", "arguments": {"operation": "awards_ranking"},
                                 "result": {"metadata": {"cinema_db": {"status": "ok", "ranking": [{"work_id": 7, "title": "Lola corre", "year": 1998}]}}}}])
    good = _orchestrator(_scoped_client({"mode": "strict_subset", "set_id": "T1.1"})).run(query="tra questi", conversation_history=[], result_sets=sets)
    assert good["scope"] == {"mode": "strict_subset", "set_id": "T1.1"} and "scope_rejected" not in good
    bad = _orchestrator(_scoped_client({"mode": "strict_subset", "set_id": "T7.7"})).run(query="tra questi", conversation_history=[], result_sets=sets)
    assert "scope" not in bad and bad["scope_rejected"] == "unknown_set"
    none = _orchestrator(_scoped_client(None)).run(query="x", conversation_history=[], result_sets=sets)
    assert "scope" not in none and "scope_rejected" not in none


def _german_sets():
    from result_sets import extract_result_sets
    rows = [{"work_id": 1, "title": "Good Bye, Lenin!", "year": 2003}, {"work_id": 2, "title": "Il nastro bianco", "year": 2009}]
    return extract_result_sets([{"tool": "cinema_sql", "arguments": {"operation": "awards_ranking", "original_language": "de"},
                                 "result": {"metadata": {"cinema_db": {"status": "ok", "ranking": rows}}}}])


def _scoped_run(plan_args, scope, **kwargs):
    class Client(ScriptedClient):
        def create(self, **kw):
            self.calls.append(kw)
            plan = json.dumps({"standalone_query": "q", "tool_name": plan_args[0], "arguments": plan_args[1], "confidence": 0.9, "scope": scope})
            return reply(plan if not kw.get("stream") else "Risposta finale.", kw)

    ran = []

    class Rag(Tool):
        name = "rag_search"

        def run(self, **kw):
            ran.append(kw)
            return super().run(**kw)

    class Wiki(Tool):
        name = "wikipedia_search"

        def run(self, **kw):
            ran.append(kw)
            return super().run(**kw)

    client = Client()
    config = {"orchestrator": {"fallback_tool": "rag_search", "final_instructions": FINAL_INSTRUCTIONS}}
    orch = LLMOrchestrator(config=config, tools=[Rag(), Wiki()], client=client)
    decision = orch.run(query="tra questi", conversation_history=[], result_sets=_german_sets(), **kwargs)
    return decision, client, ran


def test_strict_subset_never_runs_a_discovery_tool_and_answers_from_the_list_with_a_local_filter() -> None:
    scope = {"mode": "strict_subset", "set_id": "T1.1", "filter": {"field": "year", "op": "gt", "value": 2020}}
    decision, client, ran = _scoped_run(("rag_search", {"query": "luoghi"}), scope)

    assert ran == [] and decision["tool"] is None and decision["calls"] == []
    assert "blocked_by_scope" in decision["planning"]["fallbacks"] and decision["planning"]["stop_reason"] == "blocked_by_scope"
    final_input = client.calls[-1]["input"][-1]["content"]
    assert "SOLO gli elementi dell'elenco" in final_input and "Nessun elemento dell'elenco soddisfa la richiesta" in final_input
    assert "Tool usato" not in final_input
    assert len(client.calls) == 2  # planner + final answer: the filter needs no second planning


def test_strict_subset_confines_a_rag_search_to_the_list_and_drops_a_restriction_written_by_the_planner() -> None:
    scope = {"mode": "strict_subset", "set_id": "T1.1"}
    decision, client, ran = _scoped_run(("rag_search", {"query": "luoghi", "restrict_to": {"imdb_ids": ["tt9"], "titles": []}}), scope)

    assert len(ran) == 1 and decision["tools"] == ["rag_search"] and "blocked_by_scope" not in decision["planning"]["fallbacks"]
    restrict = ran[0]["params"]["restrict_to"]
    assert [t["title"] for t in restrict["titles"]] == ["Good Bye, Lenin!", "Il nastro bianco"] and restrict["imdb_ids"] == []  # the planner's own value is gone


def test_a_restriction_is_never_set_without_a_scope() -> None:
    class Client(ScriptedClient):
        def create(self, **kw):
            self.calls.append(kw)
            plan = json.dumps({"standalone_query": "q", "tool_name": "rag_search", "arguments": {"query": "x", "restrict_to": {"imdb_ids": ["tt9"]}}, "confidence": 0.9})
            return reply(plan if not kw.get("stream") else "Risposta finale.", kw)

    ran = []

    class Rag(Tool):
        name = "rag_search"

        def run(self, **kw):
            ran.append(kw)
            return super().run(**kw)

    LLMOrchestrator(config={"orchestrator": {"fallback_tool": "rag_search", "final_instructions": FINAL_INSTRUCTIONS}}, tools=[Rag()], client=Client()).run(query="q", conversation_history=[])
    assert "restrict_to" not in ran[0]["params"]


def test_strict_subset_asks_the_planner_again_when_a_step_names_no_work_of_the_list() -> None:
    scope = {"mode": "strict_subset", "set_id": "T1.1"}
    decision, client, ran = _scoped_run(("wikipedia_search", {"topic": "Una giornata particolare"}), scope)

    assert ran == [] and decision["planning"]["fallbacks"] == ["blocked_by_scope"]
    assert "Elementi ammessi: 1. Good Bye, Lenin! (2003); 2. Il nastro bianco (2009)" in client.calls[-1]["input"][-1]["content"]


def test_strict_subset_lets_a_step_on_an_item_of_the_list_run() -> None:
    scope = {"mode": "strict_subset", "set_id": "T1.1"}
    decision, client, ran = _scoped_run(("wikipedia_search", {"topic": "Il nastro bianco"}), scope)

    assert len(ran) == 1 and decision["tools"] == ["wikipedia_search"] and "blocked_by_scope" not in decision["planning"]["fallbacks"]


def test_seed_expansion_hands_the_seeds_to_the_rag_and_never_blocks_a_discovery_step() -> None:
    scope = {"mode": "seed_expansion", "set_id": "T1.1", "picks": [1]}
    decision, client, ran = _scoped_run(("rag_search", {"query": "film come questo", "seed_titles": [{"title": "Inventato"}]}), scope)

    assert len(ran) == 1 and "blocked_by_scope" not in decision["planning"]["fallbacks"]
    params = ran[0]["params"]
    assert params["seed_titles"] == [{"title": "Good Bye, Lenin!", "original_title": None, "year": 2003}] and "restrict_to" not in params  # the planner's own value is gone
    assert "non riproporli come risultati nuovi" in client.calls[-1]["input"][-1]["content"]
    assert decision["scope"]["mode"] == "seed_expansion"


def test_seeds_are_not_handed_to_a_rag_of_another_kind() -> None:
    class Client(ScriptedClient):
        def create(self, **kw):
            self.calls.append(kw)
            plan = json.dumps({"standalone_query": "q", "tool_name": "series_rag_search", "arguments": {"query": "x"}, "confidence": 0.9,
                               "scope": {"mode": "seed_expansion", "set_id": "T1.1"}})
            return reply(plan if not kw.get("stream") else "Risposta finale.", kw)

    ran = []

    class Series(Tool):
        name = "series_rag_search"

        def run(self, **kw):
            ran.append(kw)
            return super().run(**kw)

    orch = LLMOrchestrator(config={"orchestrator": {"fallback_tool": "series_rag_search", "final_instructions": FINAL_INSTRUCTIONS}}, tools=[Series()], client=Client())
    orch.run(query="serie come questi film", conversation_history=[], result_sets=_german_sets())
    assert len(ran) == 1 and "seed_titles" not in ran[0]["params"]  # the list is of films
