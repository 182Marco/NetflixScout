"""The model has no clock: today's date (Europe/Rome) and the release status are computed by the code."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from clock import RELEASED, TODAY, UPCOMING, clock_rule, release_status, today_in_rome
from tool.tmdb.models.results import Entity
from tool.tmdb.prompt_budget import _chunk

NOW = date(2026, 12, 19)


@pytest.mark.parametrize(("release", "expected"), [
    ("2026-12-18", RELEASED),   # Avengers: Doomsday, the day before
    ("2026-12-19", TODAY),
    ("2026-12-20", UPCOMING),
    ("2025-01-01", RELEASED),
    ("2027-05-01T00:00:00", UPCOMING),
    ("2026", None), ("", None), (None, None), ("not-a-date", None),
])
def test_release_status_against_today(release, expected):
    assert release_status(release, NOW) == expected


def test_today_is_the_date_in_rome_not_in_utc():
    late_utc = datetime(2026, 12, 18, 23, 30, tzinfo=timezone.utc)  # already the 19th in Rome (UTC+1)
    assert today_in_rome(late_utc) == date(2026, 12, 19)


def test_the_rule_carries_the_date_and_the_comparison():
    text = clock_rule(NOW)
    assert "2026-12-19" in text and "Europe/Rome" in text and "release_status" in text


def test_a_tmdb_chunk_carries_the_status_computed_by_the_code():
    entity = Entity(key="movie/1", kind="movie", tmdb_id=1, title="Old", release_date="2000-01-01")
    assert _chunk(entity)["release_status"] == RELEASED
    assert "release_status" not in _chunk(Entity(key="movie/2", kind="movie", tmdb_id=2, title="NoDate"))


def test_every_final_context_gets_the_clock_rule_and_the_instructions_stay_as_they_were():
    from orchestrator import LLMOrchestrator
    orch = LLMOrchestrator.__new__(LLMOrchestrator)
    orch.orchestrator_config = {"final_instructions": "BASE."}
    context = orch._build_final_context(query="Quando esce Avengers: Doomsday?", tool_results=[])
    assert "Data di oggi:" in context[-1]["content"]
    assert "Data di oggi" not in orch._final_instructions(None)
