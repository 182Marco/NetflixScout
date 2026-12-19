"""Free-SQL guard for award names: `award = 'Oscar'` matches nothing (the archive stores «premio Oscar», «Oscar al miglior attore», «Academy Award for ...»).

The awards operations match names with `_name_clause` (lower(award) / lower(category) LIKE ...). A free `sql` statement that compares the `award` column for equality
with an Oscar alias is rewritten to the same predicate on the award column; the parameter count never changes. Only the Oscar family is rewritten: any other equality
is a legitimate exact match.
"""
from __future__ import annotations

import re
from typing import Any

OSCAR_ALIASES = frozenset({"oscar", "oscars", "premio oscar", "premi oscar", "academy award", "academy awards", "premio oscar"})
_LITERAL = re.compile(r"(?P<col>\b(?:\w+\.)?award)\s*=\s*'(?P<val>[^']*)'", re.IGNORECASE)
_PLACEHOLDER = re.compile(r"(?P<col>\b(?:\w+\.)?award)\s*=\s*\?", re.IGNORECASE)


def _is_oscar(value: Any) -> bool:
    return isinstance(value, str) and " ".join(value.casefold().split()) in OSCAR_ALIASES


def _like_oscar(column: str) -> str:
    return f"lower({column}) LIKE '%oscar%'"


def normalize_award_equality(sql: str, params: list[Any]) -> tuple[str, list[Any], bool]:
    """(sql, params, changed). `column = 'Oscar'` -> `lower(column) LIKE '%oscar%'`; `column = ?` with an Oscar alias as parameter -> `lower(column) LIKE ?` and `%oscar%`."""
    changed = False

    def literal(m: re.Match[str]) -> str:
        nonlocal changed
        if not _is_oscar(m.group("val")):
            return m.group(0)
        changed = True
        return _like_oscar(m.group("col"))

    out = _LITERAL.sub(literal, sql)
    new_params = list(params)
    pieces: list[str] = []
    last = 0
    for m in _PLACEHOLDER.finditer(out):
        index = out.count("?", 0, m.start())  # the `?` before the match are the parameters before it (the literals were rewritten without any `?`)
        if index < len(new_params) and _is_oscar(new_params[index]):
            pieces.append(out[last:m.start()] + f"lower({m.group('col')}) LIKE ?")
            last = m.end()
            new_params[index] = "%oscar%"
            changed = True
    pieces.append(out[last:])
    return "".join(pieces), new_params, changed
