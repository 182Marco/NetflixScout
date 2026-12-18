from __future__ import annotations

from result_sets import MAX_SETS, extract_result_sets, push_sets
from turn import STEP_TMDB_CALLS


def _cinema(data, **args):
    return {"tool": "cinema_sql", "arguments": {"operation": "awards_ranking", **args},
            "result": {"outcome": {"status": "ok"}, "metadata": {"cinema_db": {"status": "ok", **data}}}}


def test_awards_ranking_becomes_a_movie_set_with_the_filters_of_the_call():
    ranking = [{"position": i, "work_id": 100 + i, "title": f"Film {i}", "original_title": f"Orig {i}", "year": 2000 + i, "awards_won": 10 - i} for i in range(1, 11)]
    [rs] = extract_result_sets([_cinema({"ranking": ranking, "type": "film"}, original_language="de", limit=10)])
    assert (rs.kind, rs.source_tool, rs.operation) == ("movie", "cinema_sql", "awards_ranking")
    assert rs.filters["original_language"] == "de" and len(rs.items) == 10
    assert (rs.items[0].work_id, rs.items[0].original_title, rs.items[0].year) == (101, "Orig 1", 2001)
    assert rs.items[0].original_language is None  # a set-level filter is not copied into the items


def test_film_rag_series_rag_and_tmdb_sets():
    rag = {"tool": "rag_search", "arguments": {"query": "x"}, "result": {"metadata": {"films": [
        {"n": 1, "imdb_id": "tt0000001", "title": "A", "year": 1999, "directors": ["D"], "countries": ["Italy"]}]}}}
    ser = {"tool": "series_rag_search", "arguments": {}, "result": {"metadata": {"series_rag": {"items": [{"n": 1, "title": "S", "year": 2010, "imdb_id": "tt0000002"}]}}}}
    tmdb = {"tool": "tmdb_search", "arguments": {}, "result": {"trace": [{"kind": STEP_TMDB_CALLS, "data": {"items": [
        {"id": 5, "media_type": "movie", "title": "M", "release_date": "2001-02-03", "original_language": "fr"},
        {"id": 6, "media_type": "tv", "title": "T", "release_date": "2005-01-01"}]}}]}}
    sets = extract_result_sets([rag, ser, tmdb], turn_index=3)
    assert [s.set_id for s in sets] == ["T3.1", "T3.2", "T3.3", "T3.4"]
    assert [s.kind for s in sets] == ["movie", "series", "movie", "series"]
    assert (sets[0].items[0].imdb_id, sets[0].items[0].director, sets[0].items[0].country) == ("tt0000001", "D", "Italy")
    assert (sets[2].items[0].tmdb_id, sets[2].items[0].year, sets[2].items[0].original_language) == (5, 2001, "fr")


def test_errors_empty_results_and_unknown_tools_produce_nothing():
    bad = {"tool": "rag_search", "arguments": {}, "result": {"outcome": {"status": "error"}, "metadata": {"films": [{"title": "A"}]}}}
    empty = {"tool": "rag_search", "arguments": {}, "result": {"metadata": {"films": []}}}
    other = {"tool": "omdb_search", "arguments": {}, "result": {"metadata": {"films": [{"title": "A"}]}}}
    junk = {"tool": "rag_search", "arguments": {}, "result": {"metadata": {"films": [{"title": ""}, "x", {"year": 1}]}}}
    assert extract_result_sets([bad, empty, other, junk]) == []


def test_queue_is_fifo_and_a_turn_without_lists_leaves_it_alone():
    make = lambda i: extract_result_sets([_cinema({"ranking": [{"work_id": i, "title": f"F{i}", "year": 2000}]})], turn_index=i)
    queue: list = []
    for i in range(1, 7):
        queue = push_sets(queue, make(i))
    assert [s.set_id for s in queue] == [f"T{i}.1" for i in range(3, 7)] and len(queue) == MAX_SETS
    assert push_sets(queue, []) == queue and push_sets(queue, [])  is not queue


def test_next_turn_index_and_planner_block():
    from result_sets import next_turn_index, sets_block
    assert next_turn_index([]) == 1 and sets_block([]) == ""
    ranking = [{"work_id": 7, "title": "Good Bye, Lenin!", "original_title": "Good Bye Lenin!", "year": 2003}]
    queue = extract_result_sets([_cinema({"ranking": ranking}, original_language="de")], turn_index=2)
    assert next_turn_index(queue) == 3
    block = sets_block(queue)
    assert "[T2.1] movie from cinema_sql/awards_ranking; original_language=de" in block
    assert "1. Good Bye, Lenin! (2003) {work_id=7}" in block


def test_handle_query_returns_and_receives_the_queue(monkeypatch):
    import app as app_module
    from turn import NullObserver
    seen = {}

    class Orchestrator:
        def run(self, **kw):
            seen.update(kw)
            return {"final_answer": "ok", "tool": "cinema_sql", "tools": ["cinema_sql"], "calls": [_cinema({"ranking": [{"work_id": 1, "title": "A", "year": 2000}]}, original_language="de")]}

    monkeypatch.setattr(app_module, "classify_query_domain", lambda q, c: {"is_cinema": True, "language": "it", "topic": "cinema_related"})
    cfg = {"orchestrator": {"classifier_context_messages": 0, "memory_window_size": 99}}
    first = app_module.handle_query({"config": cfg, "orchestrator": Orchestrator()}, "q1", [], None, NullObserver())
    assert "result_sets" not in seen and [s.set_id for s in first.result_sets] == ["T1.1"]
    second = app_module.handle_query({"config": cfg, "orchestrator": Orchestrator()}, "q2", first.history, None, NullObserver(), result_sets=first.result_sets)
    assert [s.set_id for s in seen["result_sets"]] == ["T1.1"] and [s.set_id for s in second.result_sets] == ["T1.1", "T2.1"]


# ---- scope ----------------------------------------------------------------------------------------------------------------------------
def _queue():
    ranking = [{"work_id": i, "title": f"F{i}", "year": 2000 + i} for i in range(1, 6)]
    return extract_result_sets([_cinema({"ranking": ranking}, original_language="de")], turn_index=1)


def test_a_valid_scope_is_accepted_with_picks_and_a_simple_filter():
    from result_sets import STRICT_SUBSET, parse_scope
    scope, why = parse_scope({"scope": {"mode": "strict_subset", "set_id": "T1.1", "picks": [1, 3, 3],
                                        "filter": {"field": "year", "op": "gte", "value": "2002"}}}, _queue())
    assert why is None and scope.mode == STRICT_SUBSET and scope.picks == (1, 3)
    assert (scope.filter.field, scope.filter.op, scope.filter.value) == ("year", "gte", 2002)
    assert scope.as_dict()["filter"] == {"field": "year", "op": "gte", "value": 2002}


def test_a_rejected_scope_is_dropped_with_a_reason_never_repaired():
    from result_sets import parse_scope
    q = _queue()
    cases = [
        ({"scope": {"mode": "strict_subset", "set_id": "T9.9"}}, q, "unknown_set"),
        ({"scope": {"mode": "everything", "set_id": "T1.1"}}, q, "unknown_mode"),
        ({"scope": {"mode": "strict_subset", "set_id": "T1.1", "picks": [6]}}, q, "invalid_picks"),
        ({"scope": {"mode": "strict_subset", "set_id": "T1.1"}}, [], "no_sets"),
        ("not a dict", q, None),
        ({}, q, None),
        ({"scope": None}, q, None),
    ]
    for payload, queue, reason in cases:
        assert parse_scope(payload, queue) == (None, reason), payload


def test_a_bad_filter_is_dropped_alone_and_seed_expansion_takes_no_filter():
    from result_sets import parse_scope
    q = _queue()
    for bad in ({"field": "title", "op": "eq", "value": "x"}, {"field": "year", "op": "like", "value": 1}, {"field": "year", "op": "eq", "value": "abc"},
                {"field": "country", "op": "gt", "value": "it"}):
        scope, why = parse_scope({"scope": {"mode": "strict_subset", "set_id": "T1.1", "filter": bad}}, q)
        assert why is None and scope.filter is None and scope.set_id == "T1.1"
    seed, why = parse_scope({"scope": {"mode": "seed_expansion", "set_id": "T1.1", "filter": {"field": "year", "op": "eq", "value": 2001}}}, q)
    assert why is None and seed.filter is None


def test_the_planner_block_carries_the_scope_rule_only_with_lists():
    from result_sets import sets_block
    assert sets_block([]) == "" and "scope" in sets_block(_queue())


# ---- strict_subset guard, local filter, empty result ---------------------------------------------------------------------------------
def _german_queue():
    rows = [{"position": 1, "work_id": 1, "title": "Good Bye, Lenin!", "original_title": "Good Bye Lenin!", "year": 2003},
            {"position": 2, "work_id": 2, "title": "Il nastro bianco", "original_title": "Das weiße Band", "year": 2009},
            {"position": 3, "work_id": 3, "title": "Canaris", "original_title": "Canaris", "year": 1954}]
    return extract_result_sets([_cinema({"ranking": rows}, original_language="de")], turn_index=1)


def _scope(**kw):
    from result_sets import parse_scope
    scope, why = parse_scope({"scope": {"mode": "strict_subset", "set_id": "T1.1", **kw}}, _german_queue())
    assert why is None
    return scope


def test_local_filter_runs_on_the_metadata_of_the_items_and_counts_what_it_cannot_check():
    from result_sets import scope_items
    q = _german_queue()
    after = scope_items(_scope(filter={"field": "year", "op": "gt", "value": 2000}), q)
    assert [i.title for i in after.items] == ["Good Bye, Lenin!", "Il nastro bianco"] and after.filtered_out == 1 and after.unknown == 0
    german = scope_items(_scope(filter={"field": "original_language", "op": "eq", "value": "DE"}), q)
    assert len(german.items) == 3  # the list was built with original_language=de: every item satisfies it
    french = scope_items(_scope(filter={"field": "original_language", "op": "eq", "value": "fr"}), q)
    assert french.items == () and french.filtered_out == 3
    unknown = scope_items(_scope(filter={"field": "director", "op": "eq", "value": "Haneke"}), q)
    assert unknown.items == () and unknown.unknown == 3 and unknown.filtered_out == 0  # the data does not say: not a match, not a miss
    picked = scope_items(_scope(picks=[2]), q)
    assert [i.title for i in picked.items] == ["Il nastro bianco"]


def test_guard_blocks_discovery_and_works_outside_the_list_and_allows_entities_of_the_list():
    from result_sets import check_scope_step, scope_items
    q = _german_queue()
    sc = _scope(picks=[1, 2])
    allowed = scope_items(sc, q)
    ok = lambda tool, args: check_scope_step(sc, allowed, tool, args)
    assert ok("rag_search", {"query": "film ambientati in montagna"}) == (True, "")  # confined by the orchestrator to the list
    assert ok("series_rag_search", {"query": "x"}) == (False, "wrong_kind")  # a list of films
    assert ok("tmdb_search", {"requests": [{"operation": "discover_movies"}]}) == (False, "no_work_named")
    assert ok("wikipedia_search", {"topic": "Una giornata particolare"}) == (False, "outside_the_set")
    assert ok("cinema_sql", {"operation": "work_card", "work_id": 3}) == (False, "outside_the_set")  # in the list, but not picked
    assert ok("wikipedia_search", {"topic": "Das weiße Band (film)"})[0] is True
    assert ok("cinema_sql", {"operation": "work_card", "work_id": 1})[0] is True
    assert ok("omdb_search", {"titles": [{"title": "Good Bye Lenin!"}, {"title": "Das weisse Band"}]})[0] is True
    assert ok("omdb_search", {"titles": [{"title": "Good Bye Lenin!"}, {"title": "Satantango"}]}) == (False, "outside_the_set")
    assert ok("youtube_search", {}) == (False, "no_work_named")


def test_scope_block_declares_the_limit_and_never_promotes_when_nothing_matches():
    from result_sets import scope_block, scope_items
    q = _german_queue()
    sc = _scope(filter={"field": "year", "op": "gt", "value": 2020})
    allowed = scope_items(sc, q)
    text = scope_block(sc, allowed, q[0])
    assert "Nessun elemento dell'elenco soddisfa la richiesta" in text and "non promuovere" in text and "original_language=de" in text
    full = scope_block(_scope(), scope_items(_scope(), q), q[0])
    assert "Elementi ammessi: 1. Good Bye, Lenin! (2003); 2. Il nastro bianco (2009); 3. Canaris (1954)" in full


def test_an_empty_allowed_set_blocks_every_tool_and_the_payload_carries_ids_and_titles():
    from result_sets import check_scope_step, restrict_payload, scope_items
    q = _german_queue()
    nothing = _scope(filter={"field": "year", "op": "gt", "value": 2020})
    allowed = scope_items(nothing, q)
    assert check_scope_step(nothing, allowed, "rag_search", {"query": "x"}) == (False, "empty_set")
    assert check_scope_step(nothing, allowed, "wikipedia_search", {"topic": "Canaris"}) == (False, "empty_set")
    full = scope_items(_scope(picks=[1, 3]), q)
    payload = restrict_payload(full)
    assert payload["imdb_ids"] == [] and [t["title"] for t in payload["titles"]] == ["Good Bye, Lenin!", "Canaris"]
    assert payload["titles"][0] == {"title": "Good Bye, Lenin!", "original_title": "Good Bye Lenin!", "year": 2003}


def test_seeds_are_the_picked_items_capped_and_the_block_says_they_are_not_new():
    from result_sets import MAX_SEEDS, parse_scope, seed_block, seed_items, seed_payload
    q = _german_queue()
    sc, why = parse_scope({"scope": {"mode": "seed_expansion", "set_id": "T1.1", "picks": [2]}}, q)
    assert why is None
    seeds = seed_items(sc, q)
    assert [s.title for s in seeds] == ["Il nastro bianco"]
    assert seed_payload(seeds) == [{"title": "Il nastro bianco", "original_title": "Das weiße Band", "year": 2009}]
    assert "non riproporli come risultati nuovi" in seed_block(sc, seeds) and seed_block(sc, ()) == ""
    many = extract_result_sets([_cinema({"ranking": [{"work_id": i, "title": f"F{i}", "year": 2000} for i in range(1, 21)]})])
    sc2, _ = parse_scope({"scope": {"mode": "seed_expansion", "set_id": "T1.1"}}, many)
    assert len(seed_items(sc2, many)) == MAX_SEEDS


def test_the_reported_conversation_end_to_end_offline(monkeypatch):
    """«10 film tedeschi più premiati» then «tra questi, quelli fatti meglio per i luoghi»: the second turn may only look inside the first list."""
    import json
    import app as app_module
    from orchestrator import LLMOrchestrator
    from stream_support import reply
    from turn import NullObserver

    ranking = [{"position": i, "work_id": i, "title": f"Film {i}", "original_title": f"Orig {i}", "year": 2000 + i, "awards_won": 9 - i} for i in range(1, 6)]
    seen = {"rag": []}
    plans = iter([
        {"tool_name": "cinema_sql", "arguments": {"operation": "awards_ranking", "original_language": "de", "limit": 5}},
        {"tool_name": "rag_search", "arguments": {"query": "luoghi"}, "scope": {"mode": "strict_subset", "set_id": "T1.1"}},
    ])

    class Client:
        def __init__(self):
            self.responses = self

        def create(self, **kw):
            if kw.get("stream"):
                return reply("Risposta.", kw)
            return reply(json.dumps({"standalone_query": "q", "confidence": 0.9, **next(plans)}), kw)

    class Cinema:
        name, description, input_schema = "cinema_sql", "d", {}

        def run(self, **kw):
            return {"query": "q", "chunks": [], "metadata": {"cinema_db": {"status": "ok", "ranking": ranking, "type": "film"}}, "trace": []}

    class Rag:
        name, description, input_schema = "rag_search", "d", {}

        def run(self, **kw):
            seen["rag"].append(kw["params"])
            return {"query": "q", "chunks": [], "metadata": {}, "trace": []}

    cfg = {"orchestrator": {"classifier_context_messages": 0, "memory_window_size": 99, "fallback_tool": "rag_search", "final_instructions": "F"}}
    orch = LLMOrchestrator(config=cfg, tools=[Cinema(), Rag()], client=Client())
    monkeypatch.setattr(app_module, "classify_query_domain", lambda q, c: {"is_cinema": True, "language": "it", "topic": "cinema_related"})
    app = {"config": cfg, "orchestrator": orch}
    first = app_module.handle_query(app, "10 film tedeschi più premiati", [], None, NullObserver())
    second = app_module.handle_query(app, "tra questi, quelli fatti meglio per i luoghi", first.history, None, NullObserver(), result_sets=first.result_sets)

    restrict = seen["rag"][0]["restrict_to"]
    assert [t["title"] for t in restrict["titles"]] == [f"Film {i}" for i in range(1, 6)]  # nothing outside the five listed films can be searched
    assert [s.set_id for s in second.result_sets][:1] == ["T1.1"]


def test_a_turn_id_without_the_list_number_resolves_only_when_the_turn_made_one_list():
    from result_sets import parse_scope
    from turn import ResultItem, ResultSet
    one = ResultSet(set_id="T1.1", kind="movie", source_tool="rag_search", items=[ResultItem(n=1, title="A")])
    two = ResultSet(set_id="T2.1", kind="movie", source_tool="rag_search", items=[ResultItem(n=1, title="B")])
    twin = ResultSet(set_id="T2.2", kind="series", source_tool="tmdb_search", items=[ResultItem(n=1, title="C")])
    assert parse_scope({"scope": {"mode": "strict_subset", "set_id": "t1"}}, [one, two, twin])[0].set_id == "T1.1"
    assert parse_scope({"scope": {"mode": "strict_subset", "set_id": "T2"}}, [one, two, twin]) == (None, "unknown_set")  # two lists in the turn: no guess
    assert parse_scope({"scope": {"mode": "strict_subset", "set_id": "T3"}}, [one, two, twin]) == (None, "unknown_set")
