"""The system clock the model does not have: today's date and whether a release date is past, today or future.

Pure helpers (the clock is injectable): the answer must never call a title "not out yet" from memory.
"""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

TIMEZONE = "Europe/Rome"
RELEASED, TODAY, UPCOMING = "released", "today", "upcoming"


def today_in_rome(now: datetime | None = None) -> date:
    """Today's date in Europe/Rome (`now` is a timezone-aware instant, for tests)."""
    zone = ZoneInfo(TIMEZONE)
    return (now.astimezone(zone) if now else datetime.now(zone)).date()


def release_status(release_date: str | None, today: date | None = None) -> str | None:
    """`released` (before today), `today`, `upcoming` (after today); None for a missing or unreadable date.
    A date with only the year (`2026`) is not comparable and gives None."""
    if not release_date or len(release_date) < 10:
        return None
    try:
        released = date.fromisoformat(release_date[:10])
    except ValueError:
        return None
    now = today or today_in_rome()
    return RELEASED if released < now else TODAY if released == now else UPCOMING


def clock_rule(today: date | None = None) -> str:
    """The instruction of the final answer: the current date and how to compare release dates with it."""
    now = today or today_in_rome()
    return (
        f"Data di oggi: {now.isoformat()} ({TIMEZONE}). Prima di dire che un titolo «deve ancora uscire» o ha una data futura, "
        "confronta la sua data di uscita con questa data: se è uguale o precedente il titolo è già uscito; "
        "se i dati hanno release_status, fidati di quello e non della tua memoria."
    )
