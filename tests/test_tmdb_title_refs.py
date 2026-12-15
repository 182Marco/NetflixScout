"""Works the final answer cites from the model's own knowledge: looked up on TMDb with strict identity, else dropped."""
from __future__ import annotations

from tmdb_support import make_tool

from tool.tmdb.enrich import resolve_title_refs


def _details(ident, title, year, kind="movie"):
    name = {"title": title, "original_title": title} if kind == "movie" else {"name": title, "original_name": title}
    date = {"release_date": f"{year}-06-01"} if kind == "movie" else {"first_air_date": f"{year}-06-01"}
    return {"id": ident, **name, **date, "original_language": "en", "overview": "x", "vote_average": 7.0, "vote_count": 10,
            "poster_path": f"/{ident}.jpg", "translations": {"translations": []}, "credits": {"cast": [], "crew": []}}


def _routes():
    return {
        "/search/movie": lambda p: {"results": [{"id": 603, "title": "The Matrix", "original_title": "The Matrix", "release_date": "1999-03-30", "popularity": 50}]
                                    if p.get("query") == "The Matrix" else []},
        "/movie/603": _details(603, "The Matrix", 1999),
        "/search/tv": lambda p: {"results": [{"id": 1396, "name": "Breaking Bad", "original_name": "Breaking Bad", "first_air_date": "2008-01-20", "popularity": 90}]
                                 if p.get("query") == "Breaking Bad" else []},
        "/tv/1396": _details(1396, "Breaking Bad", 2008, "tv"),
    }


def _list(*items):
    return [{"list_id": "x", "title": "T", "kind": "mixed", "items": list(items)}]


def _title(title, year, media="movie"):
    return {"source": "title", "media_type": media, "title": title, "year": year, "quote": f"{title}.", "reason": "r"}


TMDB = {"source": "tmdb", "media_type": "movie", "id": 7, "quote": "Altro.", "reason": "r"}


def test_a_verified_title_becomes_a_tmdb_reference_and_a_card_with_the_model_title_as_alias() -> None:
    tool, transport = make_tool(_routes())
    lists, trace, rows = resolve_title_refs(tool, _list(TMDB, _title("The Matrix", 1999), _title("Breaking Bad", None, "tv")), poster_calls=10)
    assert [(i["source"], i["media_type"], i["id"]) for i in lists[0]["items"]] == [("tmdb", "movie", 7), ("tmdb", "movie", 603), ("tmdb", "tv", 1396)]
    assert [r["status"] for r in rows] == ["matched", "matched"]
    assert {c["id"] for c in trace[0]["data"]["items"]} == {603, 1396} and all(c["poster_path"] for c in trace[0]["data"]["items"])
    assert all(c["aliases"] for c in trace[0]["data"]["items"]) and "/search/movie" in transport.paths


def test_an_unknown_or_wrong_year_title_is_dropped_never_guessed() -> None:
    tool, _ = make_tool(_routes())
    lists, trace, rows = resolve_title_refs(tool, _list(_title("Film Inesistente", 2001), _title("The Matrix", 1950)), poster_calls=10)
    assert lists[0]["items"] == [] and trace == []
    assert [r["status"] for r in rows] == ["not_found", "not_found"] or all(r["status"] != "matched" for r in rows)


def test_without_title_references_nothing_is_called() -> None:
    tool, transport = make_tool(_routes())
    original = _list(TMDB)
    assert resolve_title_refs(tool, original, poster_calls=10) == (original, [], [])
    assert transport.paths == []


def test_the_lookup_has_its_own_small_budget_and_a_cap_of_titles() -> None:
    tool, transport = make_tool(_routes())
    lists, _, rows = resolve_title_refs(tool, _list(*[_title(f"Film {i}", 2000 + i) for i in range(9)]), poster_calls=3)
    assert len(transport.paths) <= 3 and len(rows) == 9 and sum(r.get("reason") == "too_many" for r in rows) == 3
    assert lists[0]["items"] == []


def test_a_resolved_title_reaches_the_web_lists_with_its_poster() -> None:
    from turn import TraceStep, TurnResult
    from web_lists import attach_lists

    tool, _ = make_tool(_routes())
    refs, trace, _ = resolve_title_refs(tool, _list(_title("The Matrix", 1999)), poster_calls=10)
    turn = TurnResult(query="q", language="it", blocked=False, answer="Rivedi **The Matrix** (1999) se vuoi azione.",
                      steps=[TraceStep(**step) for step in trace], item_refs=refs)
    (web_list,) = attach_lists({}, turn)["lists"]
    assert [(i["id"], i["poster_path"]) for i in web_list["items"]] == [(603, "/603.jpg")]


# ---- related works that a tool listed without any id (Wikidata and cinema_sql relations) ---------------------------------------------------------
from tool.tmdb.enrich import cited_works_without_id  # noqa: E402

BLADE = {"id": "Q1", "title": "Blade Runner 2049", "year": 2017, "kind": "film", "description": "film"}
RELATIONS = {"metadata": {"wikidata": {"groups": {"next": [BLADE, {"id": "Q2", "title": "Il cacciatore di androidi", "year": 1968, "kind": "literary"},
                                                           {"id": "Q3", "title": "Blade Runner Black Out 2022", "year": 2017, "kind": "film"}],
                                       "source": [{"id": "Q4", "title": "With Id", "year": 2000, "kind": "film", "imdb_id": "tt0000001"}]}}}}


def test_only_the_works_without_id_that_the_answer_names_are_looked_up() -> None:
    answer = "Il seguito è Blade Runner 2049 (2017); il romanzo Il cacciatore di androidi ispirò il primo. With Id c'entra poco."
    assert [(w["title"], w["year"], w["media_type"]) for w in cited_works_without_id([RELATIONS], answer)] == [("Blade Runner 2049", 2017, "movie")]
    assert cited_works_without_id([RELATIONS], "Nessun titolo citato.") == []
    assert cited_works_without_id([RELATIONS], "Blade Runner 20490 è un altro titolo.") == []            # whole words only


def test_a_cited_related_work_without_id_gets_its_card_through_the_title_lookup() -> None:
    from turn import TraceStep, TurnResult
    from web_lists import attach_lists

    routes = {"/search/movie": lambda p: {"results": [{"id": 335984, "title": "Blade Runner 2049", "original_title": "Blade Runner 2049", "release_date": "2017-10-04", "popularity": 80}]
                                          if p.get("query") == "Blade Runner 2049" else []},
              "/movie/335984": _details(335984, "Blade Runner 2049", 2017)}
    tool, transport = make_tool(routes)
    answer = "Il film collegato è **Blade Runner 2049** (2017), che segue il primo."
    extra = cited_works_without_id([RELATIONS], answer)
    refs, trace, rows = resolve_title_refs(tool, [], poster_calls=10, extra=extra)
    assert refs == [] and [r["status"] for r in rows] == ["matched"]
    assert len([p for p in transport.paths if p.startswith("/search")]) == 1                        # one lookup, only for the cited work
    turn = TurnResult(query="q", language="it", blocked=False, answer=answer, steps=[TraceStep(**s) for s in trace], item_refs=[])
    (web_list,) = attach_lists({}, turn)["lists"]
    assert [(i["id"], i["poster_path"]) for i in web_list["items"]] == [(335984, "/335984.jpg")]


def test_the_title_lookup_of_a_related_work_does_not_guess_a_wrong_year() -> None:
    routes = {"/search/movie": lambda p: {"results": [{"id": 9, "title": "Blade Runner 2049", "original_title": "Blade Runner 2049", "release_date": "1950-01-01", "popularity": 1}]},
              "/movie/9": _details(9, "Blade Runner 2049", 1950)}
    tool, _ = make_tool(routes)
    _, trace, rows = resolve_title_refs(tool, [], poster_calls=10, extra=cited_works_without_id([RELATIONS], "Blade Runner 2049 (2017)"))
    assert trace == [] and rows[0]["status"] != "matched"
