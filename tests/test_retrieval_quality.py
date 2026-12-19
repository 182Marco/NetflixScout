"""Retrieval quality of the two RAGs: hard constraints are filters (never embedded text), default floors against junk, cited references and
already-shown works never come back. Offline: in-memory Qdrant and index fakes."""
from __future__ import annotations

import json

import numpy as np
import pytest
from qdrant_client import QdrantClient, models

import app as app_module
from orchestrator import LLMOrchestrator
from pipelines.wikipedia_series.index import point_id
from result_sets import exclude_payload, shown_block
from tests.test_film_index import FakeIndex, embed, film, sig, titles
from tests.test_orchestrator import reply  # noqa: F401  (fake streaming reply used by the orchestrator scenario)
from tool.rag.film.retrieval.index import FilmIndex
from tool.rag.film.retrieval.models import Signals
from tool.rag.film.retrieval.search import Settings, search
from tool.rag.series import retrieval as R
from turn import NullObserver, ResultItem, ResultSet


# ---- film: constraints are filters ------------------------------------------------------------------------------------------------------
def _must(flt):
    return {c.key: c for c in (flt.must or [])}


def test_avoided_countries_and_the_default_year_floor_are_qdrant_filters() -> None:
    index = FilmIndex(url="http://unused", collection="c", client=object())
    flt = index.positive_filter(Signals(positive_it="x", positive_en="x", avoid_countries=["Stati Uniti"]), min_year=1960)
    assert flt.must_not[0].key == "country" and flt.must_not[0].match.any == ["Stati Uniti"]
    assert _must(flt)["year"].range.gte == 1960
    asked = index.positive_filter(Signals(positive_it="x", positive_en="x", year_from=1990), min_year=1960)
    assert _must(asked)["year"].range.gte == 1990                      # the request's own year wins over the default floor
    assert index.positive_filter(Signals(positive_it="x", positive_en="x")) is None


def test_the_default_floors_are_skipped_for_old_films_years_and_people() -> None:
    idx = FakeIndex([film("a", "Muto", 0.0, year=1915), film("b", "Oggi", 0.1)])
    asked = []                                                            # FakeIndex ignores filters: check what the index was asked
    idx.positive_filter = lambda sg, restrict=None, min_year=None: asked.append(min_year)
    for s in (sig(), sig(historical_ok=True), sig(year_to=1930), sig(directors=["Fritz Lang"]), sig(actors=["Buster Keaton"])):
        search(idx, embed, s, "q", k=2, settings=Settings())
    assert asked == [1960, None, None, None, None]


def test_candidates_below_the_similarity_floor_are_dropped_and_counted() -> None:
    idx = FakeIndex([film("a", "Near", 0.0), film("b", "Far", 1.3)])      # cos(1.3) = 0.27 < 0.30
    out = search(idx, embed, sig(), "q", k=5, settings=Settings())
    assert titles(out) == ["Near"] and out.notes["below_similarity_floor"] == 1
    assert titles(search(idx, embed, sig(historical_ok=True), "q", k=5, settings=Settings())) == ["Near", "Far"]


def test_works_already_shown_are_left_out_of_a_new_search() -> None:
    idx = FakeIndex([film("a", "Gia visto", 0.0, imdb="tt0000001"), film("b", "Nuovo", 0.1)])
    out = search(idx, embed, sig(), "q", k=5, settings=Settings(), exclude={"imdb_ids": ["tt0000001"], "titles": []})
    assert titles(out) == ["Nuovo"] and out.notes["already_shown_removed"] == 1


# ---- series: references by original title, countries, floors, already shown ---------------------------------------------------------------
DIM = 8


def _vec(i: int) -> list[float]:
    v = np.zeros(DIM, dtype=np.float32)
    v[i % DIM] = 1.0
    return v.tolist()


def _mk(rid, title, original, i, **kw):
    p = {"record_id": rid, "entity_type": "series", "title": title, "original_title": original, "title_norm": R.norm(title), "title_base_norm": R.base_title_norm(title),
         "original_title_norm": R.norm(original), "default_search_eligible": True, "plot_text": "trama", "year": kw.pop("year", 2020), "country": kw.pop("country", ["Italia"]), **kw}
    return models.PointStruct(id=point_id(rid), vector=_vec(i), payload=p)


@pytest.fixture()
def series_index():
    c = QdrantClient(":memory:")
    c.create_collection("t", vectors_config=models.VectorParams(size=DIM, distance=models.Distance.COSINE))
    c.upsert("t", points=[
        _mk("s1", "Scissione (serie televisiva)", "Severance", 0, country=["Stati Uniti d'America"]),
        _mk("s2", "Dark (serie televisiva)", "Dark", 0, country=["Germania"]),
        _mk("s3", "Nuova", "New", 0, country=["Italia"]),
        _mk("s4", "Americana", "American", 0, country=["Stati Uniti"]),
        _mk("s5", "Antica", "Old", 0, year=1955),
        _mk("s6", "Lontana", "Far", 3, year=2020),
    ])
    return R.SeriesIndex(client=c, collection="t")


def _run(series_index, sg, **kw):
    embed_ = lambda texts: np.stack([np.asarray(_vec(0), dtype=np.float32) for _ in texts])  # noqa: E731
    return R.search(series_index, embed_, sg, k=10, **kw)


def _names(out):
    return {it.title for it in out.items}


def test_a_reference_named_by_its_original_title_is_never_returned(series_index) -> None:
    sg = R.SeriesSignals(positive_it="x", positive_en="x", like_titles=["Dark", "Severance"])   # the catalogue calls it "Scissione", the user wrote "Severance"
    out = _run(series_index, sg, settings=R.Settings(default_min_year=None, min_similarity=0))
    assert "Scissione (serie televisiva)" not in _names(out) and "Dark (serie televisiva)" not in _names(out) and "Nuova" in _names(out)


def test_avoided_countries_cover_every_spelling_of_the_country(series_index) -> None:
    sg = R.SeriesSignals(positive_it="x", positive_en="x", avoid_countries=["Stati Uniti"])
    out = _run(series_index, sg, settings=R.Settings(default_min_year=None, min_similarity=0))
    assert {"Scissione (serie televisiva)", "Americana"}.isdisjoint(_names(out)) and "Nuova" in _names(out)


def test_default_floors_skip_old_and_dissimilar_series_unless_asked(series_index) -> None:
    out = _run(series_index, R.SeriesSignals(positive_it="x", positive_en="x"), settings=R.Settings())
    assert {"Antica", "Lontana"}.isdisjoint(_names(out)) and out.notes["below_similarity_floor"] == 1
    old = _run(series_index, R.SeriesSignals(positive_it="x", positive_en="x", historical_ok=True), settings=R.Settings())
    assert "Antica" in _names(old)


def test_series_already_shown_are_left_out(series_index) -> None:
    sg = R.SeriesSignals(positive_it="x", positive_en="x")
    out = _run(series_index, sg, settings=R.Settings(default_min_year=None, min_similarity=0),
               exclude={"imdb_ids": [], "titles": [{"title": "Nuova", "original_title": "New", "year": 2020}]})
    assert "Nuova" not in _names(out) and out.notes["already_shown_removed"] == 1


# ---- the lists of earlier turns: country comparison, exclusion, the answer's reminder ------------------------------------------------------
def _set(kind, *items) -> ResultSet:
    return ResultSet(set_id="T1.1", kind=kind, source_tool="rag_search", items=[ResultItem(n=i, title=t, year=y, country=c, imdb_id=imdb) for i, (t, y, c, imdb) in enumerate(items, 1)])


def test_a_country_filter_reads_every_country_and_every_spelling() -> None:
    from result_sets import ScopeFilter, _holds
    ne_us = ScopeFilter("country", "ne", "stati uniti")
    assert _holds(ne_us, "Stati Uniti d'America") is False and _holds(ne_us, "USA") is False
    assert _holds(ne_us, "Germania; Stati Uniti") is False              # a co-production is American even when the US is not listed first
    assert _holds(ne_us, "Giappone") is True and _holds(ne_us, None) is None
    assert _holds(ScopeFilter("country", "eq", "regno unito"), "UK; Francia") is True


def test_exclude_payload_lists_only_the_works_of_the_kind_and_the_reminder_carries_their_country() -> None:
    queue = [_set("movie", ("Coherence", 2013, "Stati Uniti", "tt1"), ("Vivarium", 2019, "Irlanda; Belgio", None)), _set("series", ("Dark", 2017, "Germania", None))]
    payload = exclude_payload(queue, "movie")
    assert payload["imdb_ids"] == ["tt1"] and [t["title"] for t in payload["titles"]] == ["Coherence", "Vivarium"]
    assert exclude_payload(queue, "person") == {} and exclude_payload([], "movie") == {}
    text = shown_block(queue, {"movie"})
    assert "Coherence (2013) [Stati Uniti]" in text and "Vivarium (2019) [Irlanda; Belgio]" in text and "Dark" not in text and shown_block(queue, set()) == ""


def test_a_new_rag_search_gets_the_shown_works_and_the_answer_the_reminder(monkeypatch) -> None:
    seen: dict = {"rag": [], "final": []}

    class Client:
        def __init__(self):
            self.responses = self

        def create(self, **kw):
            if kw.get("stream"):
                seen["final"].append(json.dumps(kw, default=str))
                return reply("Risposta.", kw)
            return reply(json.dumps({"tool_name": "rag_search", "arguments": {"query": "un film non americano", "exclude_works": {"titles": [{"title": "Invented"}]}},
                                     "standalone_query": "q", "confidence": 0.9}), kw)

    class Rag:
        name, description, input_schema = "rag_search", "d", {}

        def run(self, **kw):
            seen["rag"].append(kw["params"])
            return {"query": "q", "chunks": [], "metadata": {}, "trace": []}

    cfg = {"orchestrator": {"classifier_context_messages": 0, "memory_window_size": 99, "fallback_tool": "rag_search", "final_instructions": "F"}}
    orch = LLMOrchestrator(config=cfg, tools=[Rag()], client=Client())
    monkeypatch.setattr(app_module, "classify_query_domain", lambda q, c: {"is_cinema": True, "language": "it", "topic": "cinema_related"})
    queue = [_set("movie", ("Coherence", 2013, "Stati Uniti", "tt1"))]
    app_module.handle_query({"config": cfg, "orchestrator": orch}, "aggiungine uno non americano", [], None, NullObserver(), result_sets=queue)
    assert [t["title"] for t in seen["rag"][0]["exclude_works"]["titles"]] == ["Coherence"]     # the code's value, never the planner's
    assert "Coherence (2013) [Stati Uniti]" in seen["final"][0]
