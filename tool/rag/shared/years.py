"""Year bounds of a request (pure): the parser's `year_from`/`year_to` made exact for «dopo il 2010» / «prima del 2010», and the range check both retrievers apply
after Qdrant so that a title outside the bounds can never reach the narrow K."""
from __future__ import annotations

import re

_YEAR = r"((?:19|20)\d\d)"
_AFTER = re.compile(r"\b(?:dopo|successiv\w*\s+al|posterior\w*\s+al|più recenti del|piu recenti del|after|later than|nach)\s+(?:il\s+|l'anno\s+|the\s+year\s+|dem\s+jahr\s+)?" + _YEAR, re.I)
_BEFORE = re.compile(r"\b(?:prima del|precedent\w*\s+al|antecedent\w*\s+al|before|earlier than|vor)\s+(?:il\s+|l'anno\s+|the\s+year\s+|dem\s+jahr\s+)?" + _YEAR, re.I)


def exact_bounds(request: str, year_from: int | None, year_to: int | None) -> tuple[int | None, int | None]:
    """«dopo il 2010» excludes 2010: when the parser kept the stated year as an inclusive bound (`year_from == 2010`) the bound moves to 2011; likewise «prima del
    2010» → `year_to` 2009. Other values (the parser already moved it, or the request says «dal 2010») are left alone."""
    text = request or ""
    after = [int(m.group(1)) for m in _AFTER.finditer(text)]
    before = [int(m.group(1)) for m in _BEFORE.finditer(text)]
    if year_from is not None and year_from in after:
        year_from += 1
    if year_to is not None and year_to in before:
        year_to -= 1
    return year_from, year_to


def in_bounds(year: int | None, year_from: int | None, year_to: int | None) -> bool:
    """Inclusive bounds. A title without a year does not pass an explicit bound (Qdrant's range filter drops it too)."""
    if year_from is None and year_to is None:
        return True
    if year is None:
        return False
    return (year_from is None or year >= year_from) and (year_to is None or year <= year_to)
