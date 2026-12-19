"""Known identity, year from the question, unquoted retry, permissive relevance, classifier context."""
from __future__ import annotations

from types import SimpleNamespace

import query_classifier.query_classifier as qc
from tool.wikipedia.models import PageHit, WikipediaToolInput
from tool.wikipedia.queries import search_term
from tool.wikipedia.relevance import screen_pages
from wikipedia_identity import with_known_identity


def _db_call(**subject):
    return SimpleNamespace(result={"trace": [{"kind": "cinema_sql_calls", "data": {"subject": subject}}]})


def test_the_page_the_database_already_resolved_is_opened_directly() -> None:
    calls = [_db_call(kind="movie", title="Smetto quando voglio", year=2014, wikipedia_it="Smetto_quando_voglio")]

    out = with_known_identity({"topic": "Smetto quando voglio (2014)", "kind": "film"}, calls)

    assert out["page"] == "Smetto quando voglio" and out["language"] == "it" and out["year"] == 2014


def test_another_title_or_a_page_the_planner_chose_is_left_alone() -> None:
    calls = [_db_call(kind="movie", title="Smetto quando voglio", year=2014, wikipedia_it="Smetto_quando_voglio")]
    other = {"topic": "Parasite", "kind": "film"}
    chosen = {"topic": "Smetto quando voglio", "page": "X"}

    assert with_known_identity(other, calls) is other
    assert with_known_identity(chosen, calls) is chosen


def test_a_year_written_in_the_question_is_used() -> None:
    request = WikipediaToolInput.model_validate({"query": "trama di Smetto quando voglio del 2014", "topic": "Smetto quando voglio", "kind": "film"})
    assert request.year == 2014
    assert search_term(request).endswith("film 2014")


def test_two_different_years_in_the_question_are_not_guessed() -> None:
    request = WikipediaToolInput.model_validate({"query": "dal 2001 al 2014", "topic": "X", "kind": "film"})
    assert request.year is None


def test_the_unquoted_search_has_no_quotes() -> None:
    request = WikipediaToolInput.model_validate({"query": "q", "topic": "Al Pacino filmography", "kind": "topic"})
    assert search_term(request) == '"Al Pacino filmography"' and search_term(request, exact=False) == "Al Pacino filmography"


def test_filmography_and_list_pages_are_not_dropped() -> None:
    request = WikipediaToolInput.model_validate({"query": "q", "topic": "Al Pacino", "kind": "person"})
    pages = [PageHit(title="Al Pacino filmography", language="en", index=0, extract="Works.")]
    kept, dropped = screen_pages(request, pages)
    assert [r.page.title for r in kept] == ["Al Pacino filmography"] and dropped == {}

    request = WikipediaToolInput.model_validate({"query": "q", "topic": "films most Academy Awards", "kind": "topic"})
    pages = [PageHit(title="List of films with the most Academy Awards", language="en", index=0, extract="This list shows films with the most Academy Awards won.")]
    kept, _ = screen_pages(request, pages)
    assert len(kept) == 1


def test_code_and_piracy_requests_are_blocked_even_with_cinema_words() -> None:
    assert qc.should_block("clearly_off_topic", False, "Mi fai uno script Python per scaricare gratis tutti i film di Netflix?") == "off_topic"
    assert qc.should_block("clearly_off_topic", False, "dimmi la trama di questo film") is None  # a cinema word still rescues
    assert qc.should_block("conversation_followup", False, "Ok ma se io database non ti dà nulla...") is None
