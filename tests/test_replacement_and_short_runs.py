from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from preferences import behavior
from result_sets import REPLACE, Scope, extract_result_sets, parse_scope, replace_block, replace_constraints
from tool.rag.film.retrieval import search as film_search
from tool.rag.film.retrieval.models import Signals
from tool.rag.series.retrieval.index import Item, _count
from tool.rag.series.retrieval.search import SHORT_RUN_EPISODES, _short_run


def _films(avoid_countries=()):
    films = [{"n": 1, "imdb_id": "tt1", "title": "Uno", "year": 2000, "countries": ["Italia"], "genres": ["commedia", "romantico"]},
             {"n": 2, "imdb_id": "tt2", "title": "Due", "year": 2001, "countries": ["Francia"], "genres": ["thriller"]},
             {"n": 3, "imdb_id": "tt3", "title": "Tre", "year": 2002, "countries": ["Spagna"], "genres": ["commedia"]}]
    trace = [{"kind": "retrieval", "data": {"signals": {"avoid_countries": list(avoid_countries)}}}]
    return {"tool": "rag_search", "arguments": {"query": "x"}, "result": {"metadata": {"films": films}, "trace": trace}}


def test_a_film_set_keeps_genres_and_the_countries_the_search_excluded():
    [rs] = extract_result_sets([_films(["Stati Uniti"])])
    assert rs.items[2].genres == "commedia" and rs.items[0].genres == "commedia; romantico"
    assert rs.filters["avoid_countries"] == ["Stati Uniti"]


def test_replace_needs_picks_and_carries_genres_and_inherited_countries():
    queue = extract_result_sets([_films(["Stati Uniti"])])
    assert parse_scope({"scope": {"mode": "replace", "set_id": "T1.1"}}, queue) == (None, "invalid_picks")
    scope, why = parse_scope({"scope": {"mode": "replace", "set_id": "T1.1", "picks": [3]}}, queue)
    assert why is None and scope.mode == REPLACE
    constraints = replace_constraints(scope, queue)
    assert constraints == {"avoid_genres": ["commedia"], "avoid_countries": ["Stati Uniti"]}
    text = replace_block(scope, queue, constraints)
    assert "3. Tre" in text and "commedia" in text and "Stati Uniti" in text and "restano" in text


def test_a_replacement_without_constraints_is_empty_and_other_modes_are_untouched():
    queue = extract_result_sets([{"tool": "rag_search", "arguments": {}, "result": {"metadata": {"films": [{"n": 1, "title": "A"}]}}}])
    assert replace_constraints(Scope(REPLACE, "T1.1", (1,)), queue) == {}
    assert replace_constraints(Scope("strict_subset", "T1.1", (1,)), queue) == {}


class _WideIndex:
    def genre_share(self, term): return 0.5     # "commedia" labels half the catalogue: normally too wide to exclude
    def resolve(self, *a, **k): return None


def _context(forced):
    embed = lambda texts: [[1.0, 0.0] for _ in texts]
    sg = Signals(positive_it="x", positive_en="x", avoid_genres_it=["commedia"])
    return film_search.build_context(_WideIndex(), embed, sg, film_search.Settings(), forced)


def test_a_genre_the_user_asked_to_leave_skips_the_too_wide_guard():
    assert _context(()).avoid_genre_terms == []                       # the parser's own guess stays protected
    assert _context(("commedia",)).avoid_genre_terms == ["commedia"]  # the user's words do not


def _series(title, episodes, subtype="tv_series"):
    it = Item("p", title, "series", title, 2010, subtype, "", None, None, None, None, None)
    it.declared_episodes = episodes
    return it


def test_declared_episode_counts_are_parsed_and_unknown_is_never_short():
    assert (_count("8"), _count("10+"), _count(None), _count("n/d")) == (8, 10, None, None)
    items = [_series("long", 120), _series("unknown", None), _series("short", 6), _series("mini", None, "miniseries")]
    notes: dict = {}
    out = _short_run(items, SHORT_RUN_EPISODES, notes)
    assert [i.title for i in out] == ["short", "mini", "unknown"]            # over the limit removed, declared/miniseries first, unknown kept last
    assert notes["episode_limit"] == {"max_episodes": 13, "removed": 1, "unknown_count": 1}


def test_medium_does_not_override_a_stricter_explicit_format():
    medium = behavior.LENGTH["medium"]
    assert "in 2 frasi" in medium and "alla lettera" in medium and "lingua" in medium
    assert "NON è un conflitto" in behavior.PLANNER_INTRO and "in 2 frasi" in behavior.PLANNER_INTRO


DB = Path(__file__).resolve().parents[1] / "cinema_db/data/cinema.v4.candidate6.sqlite3"


@pytest.mark.skipif(not DB.exists(), reason="cinema database not built on this machine")
def test_a_director_box_office_query_stays_fast_on_the_real_database():
    con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    start = time.perf_counter()
    rows = con.execute("SELECT f.work_title, f.amount FROM v_work_financial f WHERE f.kind = 'box_office' AND f.work_id IN "
                       "(SELECT work_id FROM v_credit WHERE person_name = 'Quentin Tarantino' AND role = 'director')").fetchall()
    assert rows and time.perf_counter() - start < 2.0


# ---- year bounds -----------------------------------------------------------------------------------------------------------------------
from result_sets import merge_replaced, replace_k  # noqa: E402
from tool.rag.shared.years import exact_bounds, in_bounds  # noqa: E402


def test_dopo_il_2010_excludes_2010_and_includes_2011():
    assert exact_bounds("film usciti dopo il 2010", 2010, None) == (2011, None)
    assert exact_bounds("movies released after 2010", 2010, None) == (2011, None)
    assert exact_bounds("film prima del 2010", None, 2010) == (None, 2009)
    assert exact_bounds("film dal 2010", 2010, None) == (2010, None)        # «dal» is inclusive
    assert exact_bounds("dopo il 2010", 2011, None) == (2011, None)          # the parser already moved it
    assert exact_bounds("film d'azione", 1990, None) == (1990, None)
    assert in_bounds(2010, 2011, None) is False and in_bounds(2011, 2011, None) is True
    assert in_bounds(None, 2011, None) is False and in_bounds(None, None, None) is True


def test_film_search_drops_a_title_outside_the_bounds_before_the_narrow_k():
    class Idx:
        def __init__(self): self.flt = None
        def genre_share(self, t): return 0.0
        def resolve(self, *a, **k): return None
        def positive_filter(self, sg, restrict=None, *, min_year=None):
            self.sg = sg
            return None
        def search(self, P, *, limit, flt):
            return [SimpleNamespace(point_id=str(y), film_id=None, title=f"F{y}", original_title=None, year=y, genres=[], franchise_ids=[], vector=P, score=0.0, work_format=None,
                                    imdb_id=None, directors=[], cast=[], countries=[], duration_minutes=None, wikipedia_url=None, unverified=False) for y in (2010, 2011, None)]
    idx = Idx()
    embed = lambda texts: [[1.0, 0.0] for _ in texts]
    sg = Signals(positive_it="x", positive_en="x", year_from=2010)
    out = film_search.search(idx, embed, sg, "film usciti dopo il 2010", k=5, settings=film_search.Settings(), reorder=None)
    assert [f.year for f in out.films] == [2011] and idx.sg.year_from == 2011


# ---- replace: the list the user holds -----------------------------------------------------------------------------------------------------
def test_after_a_replacement_the_active_list_has_the_new_title_in_the_place_and_the_others_kept():
    queue = extract_result_sets([_films()])
    new = extract_result_sets([{"tool": "rag_search", "arguments": {}, "result": {"metadata": {"films": [
        {"n": 1, "imdb_id": "tt9", "title": "Nuovo", "year": 2001}, {"n": 2, "imdb_id": "tt8", "title": "Scorta", "year": 2001}]}}}], turn_index=2)
    scope = {"mode": "replace", "set_id": "T1.1", "picks": [2]}
    [merged] = merge_replaced(queue, new, scope)
    assert [(it.n, it.title) for it in merged.items] == [(1, "Uno"), (2, "Nuovo"), (3, "Tre")]
    assert merge_replaced(queue, new, {"mode": "strict_subset"}) == new and merge_replaced(queue, new, None) == new
    assert replace_k(Scope(REPLACE, "T1.1", (2,))) == 2


def test_the_old_list_stays_in_the_queue_so_replaced_titles_remain_excluded():
    from result_sets import exclude_payload, push_sets
    queue = extract_result_sets([_films()])
    new = extract_result_sets([{"tool": "rag_search", "arguments": {}, "result": {"metadata": {"films": [{"n": 1, "title": "Nuovo", "year": 2001}]}}}], turn_index=2)
    queue = push_sets(queue, merge_replaced(queue, new, {"mode": "replace", "set_id": "T1.1", "picks": [2]}))
    assert {t["title"] for t in exclude_payload(queue, "movie")["titles"]} >= {"Due", "Nuovo", "Uno", "Tre"}


# ---- the replacement invariant: the removed work never comes back; the survivors stay -----------------------------------------------------------
from result_sets import same_work, without_removed  # noqa: E402
from turn import ResultItem, STEP_TMDB_CALLS, TraceStep, TurnResult  # noqa: E402


def _new(*films):
    return extract_result_sets([{"tool": "rag_search", "arguments": {}, "result": {"metadata": {"films": [dict(n=i, **f) for i, f in enumerate(films, start=1)]}}}], turn_index=2)


SCOPE = {"mode": "replace", "set_id": "T1.1", "picks": [2]}


def test_a_valid_substitute_takes_the_place_and_the_removed_title_is_recorded():
    queue = extract_result_sets([_films()])
    [merged] = merge_replaced(queue, _new({"title": "Nuovo", "year": 2001}, {"title": "Scorta", "year": 2003}), SCOPE)
    assert [(it.n, it.title) for it in merged.items] == [(1, "Uno"), (2, "Nuovo"), (3, "Tre")]
    assert [it.title for it in merged.removed] == ["Due"]


def test_an_out_of_constraint_substitute_leaves_the_place_vacant_and_the_survivors_intact():
    queue = extract_result_sets([_films()])
    [merged] = merge_replaced(queue, [], SCOPE)          # the search found nothing: only the survivors remain
    assert [(it.n, it.title) for it in merged.items] == [(1, "Uno"), (3, "Tre")]          # no Due, no renumbering
    assert [it.title for it in merged.removed] == ["Due"]


def test_the_removed_title_cannot_be_reinjected_as_the_substitute_or_the_spare():
    queue = extract_result_sets([_films()])
    # the search returns the removed film first (even under its original title / another year by one) and a duplicate of a survivor, then one valid title
    new = _new({"title": "Due", "year": 2001}, {"title": "Uno", "year": 2000}, {"title": "Valido", "year": 2005})
    [merged] = merge_replaced(queue, new, SCOPE)
    assert [it.title for it in merged.items] == ["Uno", "Valido", "Tre"]
    only_removed = merge_replaced(queue, _new({"title": "Due", "year": 2002}), SCOPE)[0]
    assert [it.title for it in only_removed.items] == ["Uno", "Tre"]


def test_removed_titles_chain_across_replacements():
    queue = extract_result_sets([_films()])
    [first] = merge_replaced(queue, _new({"title": "Nuovo", "year": 2001}), SCOPE)
    queue = [*queue, first]
    second = merge_replaced(queue, _new({"title": "Due", "year": 2001}, {"title": "Altro", "year": 2004}), {"mode": "replace", "set_id": first.set_id, "picks": [1]})[0]
    assert [it.title for it in second.items] == ["Altro", "Nuovo", "Tre"] and {it.title for it in second.removed} == {"Due", "Uno"}


def test_same_work_uses_imdb_ids_or_titles_with_compatible_years():
    a = ResultItem(n=1, title="Due", year=2001, imdb_id="tt2")
    assert same_work(a, ResultItem(n=1, title="Altro nome", imdb_id="tt2"))
    assert not same_work(a, ResultItem(n=1, title="Due", year=2001, imdb_id="tt9"))
    assert same_work(ResultItem(n=1, title="Due", year=2001), ResultItem(n=1, title="x", original_title="Due", year=2002))
    assert not same_work(ResultItem(n=1, title="Due", year=1950), ResultItem(n=1, title="Due", year=2001))
    assert same_work(ResultItem(n=1, title="Due"), ResultItem(n=1, title="due", year=2001))


def test_the_cards_never_include_a_removed_title_and_match_the_active_list():
    from web_lists import attach_lists
    queue = extract_result_sets([_films()])
    for it, name in zip(queue[0].items, ("Aurora", "Tempesta", "Orizzonte")):
        it.title = name
    [merged] = merge_replaced(queue, _new({"title": "Valido", "year": 2005}), SCOPE)
    cards = [{"id": i, "media_type": "movie", "title": t, "original_title": t, "release_date": f"{y}-01-01", "overview": "x", "vote_average": 5, "original_language": "it", "poster_path": None}
             for i, (t, y) in enumerate([("Aurora", 2000), ("Tempesta", 2001), ("Valido", 2005), ("Orizzonte", 2002)], start=1)]
    turn = TurnResult(query="q", language="it", blocked=False, answer="Ora hai Aurora, Valido e Orizzonte.", steps=[TraceStep(kind=STEP_TMDB_CALLS, title="t", data={"calls": [], "attributions": [], "items": cards})],
                      result_sets=[*queue, merged])
    shown = [item["title"] for lst in attach_lists({}, turn)["lists"] for item in lst["items"]]
    assert "Tempesta" not in shown and set(shown) == {"Aurora", "Valido", "Orizzonte"}
    kept = without_removed({"a": cards[1], "b": cards[0]}, [merged])
    assert list(kept) == ["b"] and without_removed({"a": cards[1]}, queue) == {"a": cards[1]}      # no replacement, no filtering


def test_the_replacement_block_names_the_survivors_the_vacancy_rule_and_forbids_the_removed():
    queue = extract_result_sets([_films()])
    text = replace_block(Scope(REPLACE, "T1.1", (2,)), queue, {})
    assert "1. Uno" in text and "3. Tre" in text and "vacante" in text and "mantenuti" in text
