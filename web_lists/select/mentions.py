"""Where a work is named in the answer, and whether the mention presents it.

Pure text functions shared by the references the model wrote (`select_refs`) and the scan of the
answer that makes the cards independent of the model (`scan_answer`). Everything works on a
folded copy of the answer with the SAME length as the raw text (lowercase, no accents, anything
that is not a letter or a digit becomes a space), so a position in one is a position in the other.

The checks are a guard, not proof: they do not understand meaning.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

_LEADING_ARTICLES = ("the ", "a ", "an ", "il ", "lo ", "la ", "i ", "gli ", "le ", "l ", "un ", "uno ", "una ")
# Single words and phrases (folded) that turn a mention into a non-recommendation.
CUES = (
    "non", "tranne", "escluso", "esclusi", "invece di", "a differenza di", "rispetto a", "meglio di",
    "not", "unlike", "instead of", "except", "better than", "rather than",
)
# A cue counts only inside the clause that holds the mention (back to the last punctuation mark) and within this many words.
CUE_WINDOW_WORDS = 6
_CLAUSE_BREAK = re.compile(r"[,;:.!?()\[\]\n–—]")
# Titles that are also ordinary words: a plain mention proves nothing, so they need a signal that the text names a work.
SHORT_TITLE_CHARS = 3
COMMON_TITLES = frozenset(
    "her him she he it us up now go you one two due tre lei lui noi voi loro io tu ora vita amore love life home casa "
    "blue red dark before after the end fine solo sole luna mare sogno".split()
)
_OPENERS = "*_\"“«'‘`"
_CLOSERS = "*_\"”»'’`"
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])?\s*$")


def fold(text: str) -> str:
    """Same length as `text`: lowercase letters and digits without accents, a space for everything else."""
    out = []
    for char in text:
        base = next((c for c in unicodedata.normalize("NFKD", char.casefold()) if c.isalnum() and not unicodedata.combining(c)), " ")
        out.append(base)
    return "".join(out)


def name_forms(record: dict[str, Any]) -> list[str]:
    """Folded names of a record: title, original title, aliases (the titles of the film index, in Italian), each also without its leading article."""
    forms: list[str] = []
    extra = record.get("aliases") if isinstance(record.get("aliases"), list) else []
    for title in (record.get("title"), record.get("original_title"), *extra):
        norm = " ".join(fold(title).split()) if isinstance(title, str) else ""
        if norm:
            forms.append(norm)
            forms.extend(norm[len(a):] for a in _LEADING_ARTICLES if norm.startswith(a) and norm[len(a):])
    return list(dict.fromkeys(forms))


def release_year(record: dict[str, Any]) -> str | None:
    match = re.match(r"\d{4}", str(record.get("release_date") or ""))
    return match.group() if match else None


def mentions(folded: str, forms: list[str], start: int = 0, end: int | None = None) -> list[tuple[int, int]]:
    """Spans of whole-word occurrences of any form in `folded[start:end]`, in text order (longest form wins on the same start)."""
    found: dict[int, int] = {}
    stop = len(folded) if end is None else end
    for form in forms:
        pattern = r"(?<!\w)" + r"\s+".join(re.escape(token) for token in form.split()) + r"(?!\w)"
        for match in re.finditer(pattern, folded[start:stop]):
            pos = start + match.start()
            found[pos] = max(found.get(pos, 0), start + match.end())
    return sorted(found.items())


def negated(raw: str, folded: str, pos: int) -> bool:
    """A cue before the mention, in its own clause and a few words away: «Non ti consiglio X», «Unlike X», not «Se non l'hai visto, X»."""
    lead = 0
    for match in _CLAUSE_BREAK.finditer(raw, 0, pos):
        lead = match.end()
    words = folded[lead:pos].split()[-CUE_WINDOW_WORDS:]
    text = f" {' '.join(words)} "
    return any(f" {cue} " in text for cue in CUES)


YEAR_REACH = 30  # characters after the name where its year may stand: «Parasite (기생충, 2019)», «Dune (2021)», «Dune, 2021»


def _year_after(raw: str, end: int, year: str | None) -> bool:
    """The year of the work soon after its name, on the same line (the original title may stand in between)."""
    return year is not None and re.search(rf"(?<!\d){year}(?!\d)", raw[end:end + YEAR_REACH].split("\n", 1)[0]) is not None


def has_signal(raw: str, start: int, end: int, year: str | None) -> bool:
    """The text marks the span as a title: bold/italic/quotes around it, the year soon after it, or the head of a list entry."""
    if start > 0 and raw[start - 1] in _OPENERS and end < len(raw) and raw[end] in _CLOSERS:
        return True
    if _year_after(raw, end, year):
        return True
    line_start = raw.rfind("\n", 0, start) + 1
    return bool(_BULLET.match(raw[line_start:start])) and raw[end:end + 3].lstrip()[:1] in (":", "(", "–", "—", "-", "")


def is_plain_word(form: str) -> bool:
    return " " not in form and (len(form) <= SHORT_TITLE_CHARS or form in COMMON_TITLES)


def presenting_mention(raw: str, folded: str, record: dict[str, Any], *, start: int = 0, end: int | None = None,
                       needs_year: bool = False, anchored: bool = False) -> int | None:
    """Position of the first mention of `record` that presents it, or None.

    A mention is dropped when a cue precedes it (see `negated`); when another record of the turn has the same
    title (`needs_year`) the year of this one must follow it; a one-word title that is an ordinary word needs a
    signal (`has_signal`) unless the model anchored it with a quote (`anchored`)."""
    year = release_year(record)
    forms = name_forms(record)
    for pos, stop in mentions(folded, forms, start, end):
        if negated(raw, folded, pos):
            continue
        if needs_year and not _year_after(raw, stop, year):
            continue
        if not anchored and is_plain_word(" ".join(folded[pos:stop].split())) and not has_signal(raw, pos, stop, year):
            continue
        return pos
    return None


def shares_title(key: str, record: dict[str, Any], index: dict[str, dict[str, Any]]) -> bool:
    names = set(name_forms(record))
    return any(k != key and names & set(name_forms(other)) for k, other in index.items())
