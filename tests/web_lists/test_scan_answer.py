"""Cards decided by the text of the answer: negation by clause, ordinary-word titles, homonyms, Italian titles."""
from __future__ import annotations

from turn import TraceStep
from web_lists import attach_lists
from web_lists.hydrate.index_steps import index_steps
from web_lists.select.scan_answer import scan_answer
from web_lists_support import TMDB_STEP, make_turn


def _step(*records):
    return TraceStep(kind="tmdb_calls", title="TMDb", data={"calls": [], "attributions": [], "items": list(records)})


def _movie(ident, title, year, **extra):
    return {"id": ident, "media_type": "movie", "title": title, "release_date": f"{year}-01-01", "poster_path": f"/{ident}.jpg", **extra}


def _ids(answer, *records):
    index = index_steps([_step(*records)])
    return [ref.id for ref in scan_answer(answer, index, set())]


PARASITE, HER, IT, NOI = _movie(1, "Parasite", 2019), _movie(2, "Her", 2013), _movie(3, "It", 2017), _movie(4, "Noi", 2020, aliases=["Noi"])


def test_a_negation_in_an_earlier_clause_does_not_drop_the_film() -> None:
    assert _ids("Se non l'hai visto, Parasite è un must.", PARASITE) == [1]
    assert _ids("Non ti consiglio Parasite, è crudo.", PARASITE) == []
    assert _ids("Unlike Parasite, this is gentle.", PARASITE) == []


def test_ordinary_word_titles_need_a_signal_in_the_text() -> None:
    for answer in ("Credo che lei ami il cinema, e noi anche. It was her idea.", "Per noi è così, per lei no: it depends."):
        assert _ids(answer, HER, IT, NOI) == [], answer
    assert _ids("Guarda **Her** per una storia d'amore.", HER, IT, NOI) == [2]
    assert _ids('Guarda "It" se ami l\'horror.', HER, IT, NOI) == [3]
    assert _ids("Guarda Her (2013) ieri.", HER, IT, NOI) == [2]
    assert _ids("- Noi: un horror di Peele.\n- Altro.", HER, IT, NOI) == [4]


def test_longer_titles_need_no_signal() -> None:
    assert _ids("Parasite vince l'Oscar.", PARASITE) == [1]
    assert _ids("Ho guardato Parasiteful ieri.", PARASITE) == []  # whole words only


def test_homonyms_need_their_year_after_the_name() -> None:
    old, new = _movie(10, "Dune", 1984), _movie(11, "Dune", 2021)
    assert _ids("Guarda Dune (2021), più recente.", old, new) == [11]
    assert _ids("Guarda Dune.", old, new) == []


def test_the_italian_title_of_the_index_finds_the_card() -> None:
    godfather = _movie(20, "The Godfather", 1972, aliases=["Il padrino"])
    assert _ids("Il padrino resta un classico.", godfather) == [20]
    assert _ids("The Godfather remains a classic.", godfather) == [20]


def test_order_follows_the_text_and_the_model_list_is_not_repeated() -> None:
    index = index_steps([_step(PARASITE, _movie(5, "Oldboy", 2003))])
    answer = "Prima Oldboy, poi Parasite."
    assert [r.id for r in scan_answer(answer, index, set())] == [5, 1]
    assert [r.id for r in scan_answer(answer, index, {"tmdb:movie:5"})] == [1]


def test_a_card_is_never_made_for_a_title_outside_the_results() -> None:
    turn = make_turn([], steps=[TMDB_STEP], answer="Guarda Oppenheimer e Barbie.")
    assert attach_lists({}, turn)["lists"] == []


def test_the_year_of_a_homonym_may_follow_the_original_title() -> None:
    a, b = _movie(30, "Parasite", 1982), _movie(31, "Parasite", 2019)
    answer = "- **Mutanti** (*Parasite*, 1982), di Charles Band.\n- **Parasite** (*기생충*, 2019), di Bong Joon-ho."
    assert _ids(answer, a, b) == [30, 31]
    assert _ids("Parasite è un titolo.\nUn altro film è del 2019.", a, b) == []   # the year of another line does not count
