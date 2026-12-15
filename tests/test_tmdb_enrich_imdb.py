"""RAG -> TMDb completion in IMDb mode (the film index): one `/find` per RETURNED film, never a title search, never more than max_candidates."""
from __future__ import annotations

from tmdb_support import make_tool

from tool.tmdb.enrich import ENRICHMENT_KEY, TmdbRagEnricher, select_candidates


def _found(movie_id: int, title: str) -> dict:
    return {"movie_results": [{"id": movie_id, "title": title, "original_title": title, "release_date": "2018-06-07", "poster_path": f"/{movie_id}.jpg",
                               "overview": "x", "vote_average": 7.0, "vote_count": 100, "popularity": 10.0}],
            "tv_results": [], "person_results": []}


def _chunk(title, year, imdb):
    return {"title": title, "release_year": str(year), "imdb_id": imdb, "cast": "Attore A; Attore B"}


def _enrich(chunks, routes, max_candidates=5):
    tool, transport = make_tool(routes)
    result = TmdbRagEnricher(tool=tool, max_candidates=max_candidates, by_imdb_only=True).enrich(
        tool_result={"query": "q", "chunks": chunks, "metadata": {}, "trace": []})
    return result, transport


def test_candidates_carry_their_imdb_id():
    assert select_candidates([_chunk("Hereditary", 2018, "tt7784604")], 5)[0].imdb_id == "tt7784604"


def test_one_find_per_returned_film_and_a_card_with_the_poster():
    routes = {"/find/tt7784604": _found(493922, "Hereditary"), "/find/tt1234567": _found(7, "Altro")}
    result, transport = _enrich([_chunk("Hereditary", 2018, "tt7784604"), _chunk("Altro", 2018, "tt1234567")], routes)

    rows = result["metadata"][ENRICHMENT_KEY]["candidates"]
    assert [r["status"] for r in rows] == ["matched", "matched"] and rows[0]["matched_by"] == "imdb_id"
    assert [p for p in transport.paths if p.startswith("/find")] == ["/find/tt7784604", "/find/tt1234567"]
    assert not any(p.startswith(("/search", "/movie")) for p in transport.paths)       # never a title search, never a details call
    items = result["trace"][-1]["data"]["items"]
    assert [i["id"] for i in items] == [493922, 7] and all(i.get("poster_path") for i in items)


def test_a_film_without_an_imdb_id_is_skipped_not_searched_by_title():
    result, transport = _enrich([_chunk("Senza IMDb", 2001, None)], {})
    assert result["metadata"][ENRICHMENT_KEY]["candidates"][0] == {"rank": 1, "rag_title": "Senza IMDb", "rag_year": 2001, "status": "skipped", "reason": "no_imdb_id"}
    assert transport.paths == []


def test_only_the_first_max_candidates_are_looked_up():
    chunks = [_chunk(f"F{i}", 2000 + i, f"tt{1000000 + i}") for i in range(6)]
    routes = {f"/find/tt{1000000 + i}": _found(i + 1, f"F{i}") for i in range(6)}
    result, transport = _enrich(chunks, routes, max_candidates=3)
    assert len(result["metadata"][ENRICHMENT_KEY]["candidates"]) == 3 and len([p for p in transport.paths if p.startswith("/find")]) == 3


def test_an_unknown_imdb_id_is_not_found():
    result, _ = _enrich([_chunk("X", 2000, "tt7777777")], {"/find/tt7777777": {"movie_results": [], "tv_results": [], "person_results": []}})
    assert result["metadata"][ENRICHMENT_KEY]["candidates"][0]["status"] == "not_found" and result["metadata"][ENRICHMENT_KEY]["status"] == "none"


def test_the_enrichment_never_fetches_the_genre_table():
    raw = _found(493922, "Hereditary")
    raw["movie_results"][0]["genre_ids"] = [27, 18]
    result, transport = _enrich([_chunk("Hereditary", 2018, "tt7784604")], {"/find/tt7784604": raw})
    assert result["metadata"][ENRICHMENT_KEY]["candidates"][0]["status"] == "matched"
    assert transport.paths == ["/find/tt7784604"]                                      # no /genre/movie/list


def test_a_series_result_gets_its_poster_through_enrich_candidates():
    """The series search returns no chunks: its identified results (IMDb id) are looked up with the same `/find`, and a TV result becomes a card."""
    tv = {"movie_results": [], "person_results": [], "tv_results": [{"id": 2490, "name": "The IT Crowd", "original_name": "The IT Crowd", "first_air_date": "2006-02-03",
                                                                      "poster_path": "/it.jpg", "overview": "x", "vote_average": 8.0, "vote_count": 100, "popularity": 10.0}]}
    tool, transport = make_tool({"/find/tt0487831": tv})
    result = TmdbRagEnricher(tool=tool, max_candidates=5, by_imdb_only=True).enrich(tool_result={
        "query": "q", "chunks": [], "metadata": {}, "trace": [],
        "enrich_candidates": [{"title": "IT Crowd", "release_year": 2006, "imdb_id": "tt0487831"}]})
    row = result["metadata"][ENRICHMENT_KEY]["candidates"][0]
    assert row["status"] == "matched" and row["tmdb_ref"] == "TMDb tv/2490"
    assert [p for p in transport.paths if p.startswith("/find")] == ["/find/tt0487831"]
    assert result["trace"][-1]["data"]["items"][0]["poster_path"]


# ---- tools without chunks (cinema_sql, OMDb, Wikidata, TVmaze): the works with an IMDb id in `metadata` ----------------------------------------
from tool.tmdb.enrich import metadata_candidates  # noqa: E402


def _cinema_result():
    movies = [{"work_id": i, "imdb_id": f"tt{2000000 + i}", "title": f"Film {i}", "year": 2000 + i} for i in range(1, 4)]
    movies.append({"work_id": 9, "title": "Senza id", "year": 1999})
    return {"query": "q", "chunks": [], "trace": [], "metadata": {"cinema_db": {"status": "ok", "movies": movies, "queries": [{"params": ["tt2000001"]}]}}}


def _metadata_enricher(tool, **kw):
    return TmdbRagEnricher(tool=tool, max_candidates=15, by_imdb_only=True, from_metadata=True, **kw)


def test_metadata_candidates_reads_works_with_an_imdb_id_anywhere_and_once():
    found = metadata_candidates({"a": {"movies": [{"imdb_id": "tt0111161", "title": "A", "year": 1994}, {"imdb_id": "tt0111161", "title": "A again"}],
                                       "subject": {"imdb_id": "nm0000001", "title": "A person"}, "show": {"imdb_id": "tt0903747", "name": "Breaking Bad", "premiered": "2008-01-20"}}})
    assert [(c["imdb_id"], c["title"], c["release_year"]) for c in found] == [("tt0111161", "A", "1994"), ("tt0903747", "Breaking Bad", "2008-01-20")]


def test_cinema_sql_results_get_poster_cards_through_the_imdb_id():
    routes = {f"/find/tt{2000000 + i}": _found(i, f"Film {i}") for i in range(1, 4)}
    tool, transport = make_tool(routes)
    result = _metadata_enricher(tool).enrich(tool_result=_cinema_result())
    rows = result["metadata"][ENRICHMENT_KEY]["candidates"]
    assert [r["status"] for r in rows] == ["matched"] * 3 and rows[0]["tmdb_ref"] == "TMDb movie/1"
    assert [p for p in transport.paths if p.startswith("/find")] == [f"/find/tt{2000000 + i}" for i in (1, 2, 3)]
    assert [i["id"] for i in result["trace"][-1]["data"]["items"]] == [1, 2, 3]


def test_without_the_flag_a_chunkless_result_is_left_alone():
    tool, transport = make_tool({})
    result = _cinema_result()
    assert TmdbRagEnricher(tool=tool, max_candidates=15, by_imdb_only=True).enrich(tool_result=result) is result and transport.paths == []


def test_the_poster_budget_is_separate_from_the_turn_budget():
    """A turn whose TMDb budget is spent still gets its posters; the poster budget caps the lookups of one enrichment."""
    routes = {f"/find/tt{2000000 + i}": _found(i, f"Film {i}") for i in range(1, 4)}
    tool, transport = make_tool(routes)
    spent = tool.new_context(tool._credentials(), api_language="en-US", turn_id="t1").budget
    while spent.try_reserve():
        pass
    capped = _metadata_enricher(tool, poster_calls=2).enrich(tool_result={**_cinema_result(), "turn_id": "t1"})
    statuses = [r["status"] for r in capped["metadata"][ENRICHMENT_KEY]["candidates"]]
    assert statuses == ["matched", "matched", "skipped"] and len(transport.paths) == 2


def test_an_imdb_id_that_comes_back_as_movie_and_series_gives_the_card_of_the_title_asked():
    """Live case (The Handmaid's Tale tt5834204): TMDb /find also returned a stray movie record first; the card must be the series."""
    both = {"movie_results": [{"id": 1820724, "title": "Making of Something", "original_title": "Making of Something", "release_date": "2017-01-01", "poster_path": "/x.jpg"}],
            "person_results": [], "tv_results": [{"id": 69478, "name": "The Handmaid's Tale", "original_name": "The Handmaid's Tale", "first_air_date": "2017-04-26", "poster_path": "/h.jpg"}]}
    tool, _ = make_tool({"/find/tt5834204": both})
    result = TmdbRagEnricher(tool=tool, max_candidates=5, by_imdb_only=True).enrich(tool_result={
        "query": "q", "chunks": [], "metadata": {}, "trace": [], "enrich_candidates": [{"title": "The Handmaid's Tale (serie televisiva)", "release_year": 2017, "imdb_id": "tt5834204"}]})
    assert result["metadata"][ENRICHMENT_KEY]["candidates"][0]["tmdb_ref"] == "TMDb tv/69478"
    assert [i["id"] for i in result["trace"][-1]["data"]["items"]] == [69478]
