"""The operations of `cinema_sql`: resolve the entity, run a few targeted queries, return a structured result with the data gaps stated.

Each function takes the validated request, the session and the row limit, and returns an `OpResult`. They never write SQL text of their own
(`queries.py` does) and never read outside the approved views (the session validates every statement).
"""
from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable

from . import queries as Q
from .constants import IDS_FOR_FIRST, MAX_LIMIT, ML_MIN_RATINGS, RANKING_DEFAULT_LIMIT, RANKING_MAX_LIMIT, SERIES_KINDS
from .award_sql import normalize_award_equality
from .models import CinemaSqlInput, parse_rating
from .names import normalize_name
from .resolve import AMBIGUOUS, NOT_FOUND, RESOLVED, UNVERIFIED, Resolution, _resolve_work, resolve_named, resolve_person, resolve_work
from .ml_titles import normalize_title
from .session import Session

OK, EMPTY, ERROR = "ok", "empty", "error"


@dataclass
class OpResult:
    status: str                       # ok | empty | ambiguous | unverified | not_found | error
    reason: str | None = None
    subject: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    omitted: int = 0
    data: dict[str, Any] = field(default_factory=dict)
    total: int | None = None
    shown: int = 0
    truncated: bool = False
    notes: list[str] = field(default_factory=list)
    via: str | None = None


def _unresolved(res: Resolution, *, kind: str) -> OpResult:
    notes = ["unverified"] if res.status == UNVERIFIED else []
    return OpResult(res.status, reason=res.reason, candidates=res.candidates, omitted=res.omitted, notes=notes, via=res.via)


def _group(rows: list[dict[str, Any]], key: str, fields: tuple[str, ...], collect: dict[str, str]) -> list[dict[str, Any]]:
    """One entry per `key` (a work with several roles appears once), listing each `collect` column as a deduplicated list."""
    out: OrderedDict[Any, dict[str, Any]] = OrderedDict()
    for r in rows:
        item = out.setdefault(r[key], {**{f: r[f] for f in fields}, **{name: [] for name in collect.values()}})
        for column, name in collect.items():
            if r.get(column) is not None and r[column] not in item[name]:
                item[name].append(r[column])
    return list(out.values())


def _language_notes(request: CinemaSqlInput) -> list[str]:
    """The original-language filter is always said in the answer, so the model never presents a short list as the full set of films in that language."""
    return ["original_language"] if request.original_language else []


def _with_ids(session: Session, works: list[dict[str, Any]]) -> bool:
    """Add imdb_id and tmdb_id to the first works of a list (one query) so the next step can reuse them; returns True when some works got none
    only because the list is longer than `IDS_FOR_FIRST`. The tmdb id is meaningful with the kind (film or series): both are given."""
    head = works[:IDS_FOR_FIRST]
    if not head:
        return False
    found = {r["work_id"]: r for r in session.rows(*Q.external_ids_of([w["work_id"] for w in head]))}
    for w in head:
        ids = found.get(w["work_id"], {})
        for key in ("imdb_id", "tmdb_id"):
            if ids.get(key):
                w[key] = ids[key]
    if session.schema >= 3:  # only the levels that are not 'verified' are written (the absence of the key means verified)
        levels = {r["work_id"]: r["identity_level"] for r in session.rows(*Q.identity_of([w["work_id"] for w in head]))}
        for w in head:
            if levels.get(w["work_id"]) not in (None, "verified"):
                w["identity_level"] = levels[w["work_id"]]
    return len(works) > IDS_FOR_FIRST


def _empty_or_ok(rows: Any, reason: str, **kwargs: Any) -> OpResult:
    return OpResult(OK if rows else EMPTY, reason=None if rows else reason, **kwargs)


# ---- identification ----------------------------------------------------------------------------------------------------------------
def find_work(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    res = resolve_work(session, request)
    if res.status != RESOLVED:
        return _unresolved(res, kind="work")
    notes = [] if any(res.entity.get(k) for k in ("imdb_id", "tmdb_id", "wikidata_id")) else ["no_ids"]
    return OpResult(OK, subject={"kind": "work", **res.entity}, via=res.via, notes=notes)


def find_person(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    res = resolve_person(session, name=request.person, person_id=request.person_id, wikidata_id=request.wikidata_id, birth_year=request.birth_year, include_roles=True)
    if res.status != RESOLVED:
        return _unresolved(res, kind="person")
    return OpResult(OK, subject={"kind": "person", **res.entity}, via=res.via, notes=["person"])


def work_card(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    """Facts of one work in 5 queries after the identification: crew, genres, countries, companies and money (names and franchise have their own operations)."""
    res = resolve_work(session, request)
    if res.status != RESOLVED:
        return _unresolved(res, kind="work")
    wid = res.entity["work_id"]
    credits = session.rows(*Q.credits_by_roles(wid, ["writer", "composer"], 20))
    money = session.rows(*Q.money_of(wid))
    data = {
        "writers": [c["person_name"] for c in credits if c["role"] == "writer"],
        "composers": [c["person_name"] for c in credits if c["role"] == "composer"],
        "genres": [g["genre"] for g in session.rows(*Q.genres_of(wid))],
        "countries": [c["country"] for c in session.rows(*Q.countries_of(wid))],
        "companies": _group(session.rows(*Q.companies_of(wid, 12)), "role", ("role",), {"company": "companies"}),
        "money": money,
    }
    notes = ["coverage"] + (["money"] if money else [])
    return OpResult(OK, subject={"kind": "work", **res.entity}, data=data, via=res.via, notes=notes)


# ---- credits -----------------------------------------------------------------------------------------------------------------------
def filmography(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    res = resolve_person(session, name=request.person, person_id=request.person_id, wikidata_id=request.wikidata_id, birth_year=request.birth_year, needs_credits=True)
    if res.status != RESOLVED:
        return _unresolved(res, kind="person")
    pid = res.entity["person_id"]
    args = (pid, request.role, request.type, request.year_from, request.year_to)
    rows = session.rows(*Q.filmography(*args, request.order, limit, request.original_language))
    total = session.rows(*Q.filmography_count(*args, request.original_language))[0]["works"]
    works = _group(rows, "work_id", ("work_id", "title", "year", "kind"), {"role": "roles"})
    notes = ["filmography"] + res.notes + _language_notes(request) + (["ids_partial"] if _with_ids(session, works) else [])
    truncated = total > len(works)
    if truncated:
        notes.append("limit")
    return _empty_or_ok(works, "no_credits_in_catalogue", subject={"kind": "person", **res.entity}, data={"works": works}, total=total, shown=len(works),
                        truncated=truncated, notes=notes, via=res.via)


def cast(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    res = resolve_work(session, request)
    if res.status != RESOLVED:
        return _unresolved(res, kind="work")
    wid = res.entity["work_id"]
    rows = session.rows(*Q.cast_of(wid, limit))
    total = session.rows(*Q.cast_count(wid))[0]["n"]
    people = [{"person_id": r["person_id"], "name": r["person_name"], "character": r["character_name"], "note": r["credit_note"],
               **({"billing_order": r["billing_order"]} if r.get("billing_order") is not None else {})} for r in rows]
    ordered = any(p.get("billing_order") is not None for p in people)  # schema 3: the first credited people carry IMDb's order
    notes = ["cast_order_partial" if ordered else "cast_order", "coverage"] + (["limit"] if total > len(people) else [])
    return _empty_or_ok(people, "no_cast_in_catalogue", subject={"kind": "work", **res.entity}, data={"cast": people}, total=total, shown=len(people),
                        truncated=total > len(people), notes=notes, via=res.via)


def crew(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    res = resolve_work(session, request)
    if res.status != RESOLVED:
        return _unresolved(res, kind="work")
    rows = session.rows(*Q.crew_of(res.entity["work_id"], request.role, limit))
    crew_rows = _group(rows, "role", ("role",), {"person_name": "people"})
    return _empty_or_ok(crew_rows, "no_crew_in_catalogue", subject={"kind": "work", **res.entity}, data={"crew": crew_rows}, shown=len(rows),
                        truncated=len(rows) >= limit, notes=["coverage", "crew"] + (["limit"] if len(rows) >= limit else []), via=res.via)


def collaborations(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    a = resolve_person(session, name=request.person, person_id=request.person_id, wikidata_id=request.wikidata_id, birth_year=request.birth_year, needs_credits=True)
    if a.status != RESOLVED:
        return _unresolved(a, kind="person")
    subject = {"kind": "person", **a.entity}
    if request.person_b is None and request.person_b_id is None:
        rows = session.rows(*Q.top_collaborators(a.entity["person_id"], request.role, request.role_b, limit))
        people = [{"person_id": r["person_id"], "name": r["person_name"], "works": r["works"]} for r in rows]
        return _empty_or_ok(people, "no_collaborators_in_catalogue", subject=subject, data={"collaborators": people}, shown=len(people),
                            truncated=len(people) >= limit, notes=["filmography"] + a.notes + (["limit"] if len(people) >= limit else []), via=a.via)
    b = resolve_person(session, name=request.person_b, person_id=request.person_b_id, wikidata_id=None, birth_year=None, needs_credits=True)
    if b.status != RESOLVED:
        out = _unresolved(b, kind="person")
        out.data = {"which": "second_person"}
        out.subject = subject
        return out
    if b.entity["person_id"] == a.entity["person_id"]:
        return OpResult(ERROR, reason="same_person", subject=subject)
    rows = session.rows(*Q.shared_works(a.entity["person_id"], b.entity["person_id"], request.role, request.role_b, request.order, MAX_LIMIT))
    works = _group(rows, "work_id", ("work_id", "title", "year", "kind"), {})
    for w in works:
        w["roles_of_first"] = sorted({r["role_a"] for r in rows if r["work_id"] == w["work_id"]})
        w["roles_of_second"] = sorted({r["role_b"] for r in rows if r["work_id"] == w["work_id"]})
    works = works[:limit]
    return _empty_or_ok(works, "no_shared_works_in_catalogue", subject=subject, data={"second_person": b.entity, "shared_works": works}, total=len(works), shown=len(works),
                        notes=["filmography"] + a.notes + b.notes, via=a.via)


# ---- awards ------------------------------------------------------------------------------------------------------------------------
def _like(text: str) -> str:
    cleaned = " ".join(text.replace("%", " ").replace("_", " ").casefold().split())
    return f"%{cleaned[:90]}%"


_AWARD_STOPWORDS = frozenset({"al", "alla", "allo", "ai", "agli", "alle", "del", "della", "dello", "dei", "degli", "delle", "per", "the", "for", "best", "and", "dal", "nel", "nella", "con"})


def _award_patterns(text: str) -> list[str]:
    """The significant words of an award text, each as a LIKE pattern: «Oscar miglior regista» → oscar, miglior, regista. A word of 6+ letters is cut by two
    so that «migliore» still finds «miglior». With a single word the pattern is the whole text, as it always was."""
    words = [w for w in " ".join(text.replace("%", " ").replace("_", " ").casefold().split()).split() if len(w) > 2 and w not in _AWARD_STOPWORDS]
    if len(words) < 2:
        return [_like(text)]
    return [f"%{(w[:-2] if len(w) >= 6 else w)[:40]}%" for w in words[:5]]


def awards(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    has_work = any((request.title, request.work_id, request.imdb_id, request.tmdb_id)) or (request.wikidata_id and not request.person and not request.person_id)
    subject: dict[str, Any] | None = None
    column: str | None = None
    value: Any = None
    pattern: list[str] | None = None
    via = None
    if has_work:
        res = resolve_work(session, request)
        if res.status != RESOLVED:
            return _unresolved(res, kind="work")
        column, value, subject, via = "work_id", res.entity["work_id"], {"kind": "work", **res.entity}, res.via
    elif request.person or request.person_id or request.wikidata_id:
        res = resolve_person(session, name=request.person, person_id=request.person_id, wikidata_id=request.wikidata_id, birth_year=request.birth_year)
        if res.status != RESOLVED:
            return _unresolved(res, kind="person")
        column, value, subject, via = "person_id", res.entity["person_id"], {"kind": "person", **res.entity}, res.via
    else:
        pattern = _award_patterns(request.award or "")
        if normalize_name(request.award or "") == "":
            return OpResult(NOT_FOUND, reason="no_award_name")
        if request.year and request.year_from is None and request.year_to is None:  # «who won the Oscar in 1995»: with no work to identify, `year` can only be the ceremony's
            request = request.model_copy(update={"year_from": request.year, "year_to": request.year})
    if column:
        narrow = _award_patterns(request.award) if request.award and normalize_name(request.award) else None  # "Oscar" with a work or a person: only their Oscar results
        rows = session.rows(*Q.awards_of(column, value, request.outcome, request.year_from, request.year_to, request.order, MAX_LIMIT, narrow, request.original_language))
        total = session.rows(*Q.awards_count(column, value, narrow, request.outcome, request.year_from, request.year_to, request.original_language))[0]["n"]
    else:
        exact = " ".join((request.award or "").casefold().split())
        rows = session.rows(*Q.awards_by_name(pattern, exact, request.outcome, request.year_from, request.year_to, request.order, MAX_LIMIT, request.original_language))
        total = session.rows(*Q.awards_count(None, None, pattern, request.outcome, request.year_from, request.year_to, request.original_language))[0]["n"]
    results = _awards_with_people(rows)[:limit]
    notes = ["awards"] + (["awards_person_scope"] if column == "person_id" else []) + _language_notes(request) + (["limit"] if total > len(results) else [])
    return _empty_or_ok(results, "no_award_results_recorded", subject=subject, data={"results": results}, total=total, shown=len(results), truncated=total > len(results), notes=notes, via=via)


def _awards_with_people(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per award (ceremony year, award, category, outcome, work) with the names of the people who share it: counting a prize once per recipient would make
    «how many Oscars» answer with the number of statuettes handed out, not of awards."""
    grouped: OrderedDict[tuple, dict[str, Any]] = OrderedDict()
    for r in rows:
        key = (r["year"], r["award"], r["category"], r["outcome"], r["work_id"])
        entry = grouped.setdefault(key, {**{k: v for k, v in r.items() if k not in {"person_id", "person_name"}}, "people": []})
        if r.get("person_name") and r["person_name"] not in entry["people"]:
            entry["people"].append(r["person_name"])
    return list(grouped.values())


def _ranking_people(request: CinemaSqlInput, session: Session) -> OpResult | tuple[int | None, int | None, str | None, str | None]:
    """Resolve «with X» (`person`/`person_id`) and «not X» (`exclude_person`) to person ids BEFORE the ranking: the query then filters by id with EXISTS / NOT EXISTS."""
    include_id = exclude_id = None
    with_name = without_name = None
    if request.person or request.person_id:
        res = resolve_person(session, name=request.person, person_id=request.person_id, wikidata_id=None, birth_year=request.birth_year, needs_credits=True)
        if res.status != RESOLVED:
            return _unresolved(res, kind="person")
        include_id, with_name = res.entity["person_id"], res.entity["name"]
    if request.exclude_person:
        res = resolve_person(session, name=request.exclude_person, person_id=None, wikidata_id=None, birth_year=None, needs_credits=True)
        if res.status != RESOLVED:
            return _unresolved(res, kind="person")
        exclude_id, without_name = res.entity["person_id"], res.entity["name"]
    return include_id, exclude_id, with_name, without_name


def awards_ranking(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    """Works ordered by the number of distinct awards WON, counted by the database. The original-language filter (TMDb, one verified code per work) sits in the
    same WHERE as the count, so it narrows the rows before they are grouped and ranked; works without a verified language are never ranked, only counted."""
    shown_limit = min(request.limit or RANKING_DEFAULT_LIMIT, RANKING_MAX_LIMIT)
    type_ = request.type or "film"
    pattern = _award_patterns(request.award) if request.award and normalize_name(request.award) else None
    people = _ranking_people(request, session)
    if isinstance(people, OpResult):  # a person that cannot be identified is never dropped silently: the planner and the user must see it
        return people
    include_id, exclude_id, with_person, without_person = people
    role = request.role
    rows = session.rows(*Q.awards_ranking(type_, request.year_from, request.year_to, pattern, request.min_awards or 1, shown_limit, request.original_language,
                                         include_id, exclude_id, role))
    relaxed = None
    if not rows and isinstance(pattern, list) and len(pattern) > 1:  # normalised retry: the first significant word of the award, same filters, ids only
        relaxed = pattern[:1]
        rows = session.rows(*Q.awards_ranking(type_, request.year_from, request.year_to, relaxed, request.min_awards or 1, shown_limit, request.original_language,
                                             include_id, exclude_id, role))
        pattern = relaxed if rows else pattern
    cut = len(rows) > shown_limit
    tie_cut = cut and rows[shown_limit]["awards_won"] == rows[shown_limit - 1]["awards_won"]
    rows = rows[:shown_limit]
    ids = [r["work_id"] for r in rows]
    originals = {r["work_id"]: r["original_title"] for i in range(0, len(ids), IDS_FOR_FIRST) for r in session.rows(*Q.original_titles(ids[i:i + IDS_FOR_FIRST]))}  # the SQL guard allows 16 parameters
    ranking = [{"position": i, "work_id": r["work_id"], "title": r["title"], "original_title": originals.get(r["work_id"]) or r["title"], "year": r["year"],
                "awards_won": r["awards_won"]} for i, r in enumerate(rows, start=1)]
    for i in range(0, len(ranking), IDS_FOR_FIRST):  # imdb_id and tmdb_id of every ranked work (the SQL guard allows 16 parameters): the poster cards are looked up by IMDb id
        _with_ids(session, ranking[i:i + IDS_FOR_FIRST])
    data: dict[str, Any] = {"ranking": ranking, "counted": "awards_won", "type": type_, "min_awards": request.min_awards or 1}
    if pattern:
        data["award_filter"] = request.award  # the wins counted are those of this award (names matched case-insensitively on award and category): the answer must say so
    notes = ["awards_ranking"] + _language_notes(request)
    if with_person or without_person:
        data.update({k: v for k, v in (("with_person", with_person), ("without_person", without_person)) if v})
        notes.append("ranking_person_filter")
    if relaxed and rows:
        data["award_used"] = relaxed[0].strip("%")
        notes.append("ranking_award_relaxed")
    if request.original_language:
        unverified = session.rows(*Q.awards_ranking_unverified(type_, request.year_from, request.year_to, pattern, include_id, exclude_id, role))[0]["works"]
        data["works_without_verified_language"] = unverified
        notes.append("ranking_no_language")
    notes += (["ranking_tie_cut"] if tie_cut else []) + (["limit"] if cut else []) + ["coverage"]
    return _empty_or_ok(ranking, "no_award_wins_recorded", data=data, shown=len(ranking), truncated=cut, notes=notes)


# ---- series ------------------------------------------------------------------------------------------------------------------------
def series(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    scoped = request if request.type else request.model_copy(update={"type": "series"})
    res = resolve_work(session, scoped)
    if res.status != RESOLVED:
        return _unresolved(res, kind="work")
    entity = res.entity
    subject = {"kind": "work", **entity}
    if entity["kind"] not in SERIES_KINDS:
        return OpResult(EMPTY, reason="not_a_series", subject=subject, via=res.via)
    sid = entity["work_id"]
    seasons = session.rows(*Q.seasons_of(sid, MAX_LIMIT))
    if request.season is None:
        counts: dict[int, tuple[int, int]] = {}
        ids = [s["work_id"] for s in seasons] + [sid]
        for i in range(0, len(ids), 15):
            for r in session.rows(*Q.episode_counts(ids[i:i + 15])):
                counts[r["parent_work_id"]] = (r["episodes"], r["numbered"])
        # `episodes` counts every episode row of the catalogue; `numbered_episodes` only those with a number, the safer count: an episode known both
        # from its own page and from a table row can appear twice, once without a number.
        listed = [{"season_number": s["season_number"], "title": s["title"], "episodes": counts.get(s["work_id"], (0, 0))[0],
                   "numbered_episodes": counts.get(s["work_id"], (0, 0))[1]} for s in seasons]
        loose = counts.get(sid, (0, 0))[0]
        return _empty_or_ok(listed or loose, "no_seasons_in_catalogue", subject=subject, data={"seasons": listed, "episodes_without_season": loose}, shown=len(listed),
                            notes=["series", "episode_duplicates"], via=res.via)
    season_row = next((s for s in seasons if s["season_number"] == request.season), None)
    rows = session.rows(*(Q.episodes_of(season_row["work_id"], None, limit) if season_row else Q.episodes_of(sid, request.season, limit)))
    total = None
    notes_extra: list[str] = []
    if season_row:
        total = (session.rows(*Q.episode_counts([season_row["work_id"]])) or [{"episodes": 0}])[0]["episodes"]
        notes_extra = ["episode_duplicates"]
    episodes = [{"episode_number": r["episode_number"], "title": r["title"], "original_title": r["original_title"], "date": r["release_date"]} for r in rows]
    truncated = total is not None and total > len(episodes)
    return _empty_or_ok(episodes, "season_or_episodes_not_in_catalogue", subject=subject, data={"season": request.season, "episodes": episodes}, total=total, shown=len(episodes),
                        truncated=truncated, notes=["series"] + notes_extra + (["limit"] if truncated else []), via=res.via)


# ---- companies, franchise, relations -----------------------------------------------------------------------------------------------
def companies(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    if any((request.title, request.work_id, request.imdb_id, request.tmdb_id, request.wikidata_id)):
        res = resolve_work(session, request)
        if res.status != RESOLVED:
            return _unresolved(res, kind="work")
        rows = session.rows(*Q.companies_of(res.entity["work_id"], limit))
        grouped = _group(rows, "role", ("role",), {"company": "companies"})
        return _empty_or_ok(grouped, "no_company_recorded", subject={"kind": "work", **res.entity}, data={"companies": grouped}, shown=len(rows), notes=["companies"], via=res.via)
    res = resolve_named(session, "company", request.company or "")
    if res.status != RESOLVED:
        return _unresolved(res, kind="company")
    rows = session.rows(*Q.works_of_company(res.entity["company_id"], limit))
    works = _group(rows, "work_id", ("work_id", "title", "year"), {"role": "roles"})
    return _empty_or_ok(works, "no_work_recorded_for_company", subject={"kind": "company", **res.entity}, data={"works": works}, shown=len(works),
                        truncated=len(rows) >= limit, notes=["companies"] + (["limit"] if len(rows) >= limit else []))


def franchise(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    if not request.limit:  # a saga (Star Wars, Marvel) is listed whole unless the planner asked for fewer: a watch order cut at the default limit is wrong
        limit = MAX_LIMIT
    if any((request.title, request.work_id, request.imdb_id, request.tmdb_id, request.wikidata_id)):
        res = resolve_work(session, request)
        if res.status != RESOLVED:
            return _unresolved(res, kind="work")
        subject, via = {"kind": "work", **res.entity}, res.via
        found = session.rows(*Q.franchise_of(res.entity["work_id"]))
    else:
        named = resolve_named(session, "franchise", request.franchise or "")
        if named.status != RESOLVED:
            return _unresolved(named, kind="franchise")
        subject, via = {"kind": "franchise", **named.entity}, None
        found = [{"franchise_id": named.entity["franchise_id"], "franchise": named.entity["name"]}]
    listed = []
    for f in found[:2]:
        members = session.rows(*Q.franchise_members(f["franchise_id"], limit))
        partial = _with_ids(session, members)
        listed.append({"franchise": f["franchise"], "members": members, "truncated": len(members) >= limit, "ids_partial": partial})
    cut = any(f["truncated"] for f in listed)
    return _empty_or_ok(listed, "no_franchise_recorded", subject=subject, data={"franchises": listed}, shown=sum(len(f["members"]) for f in listed), truncated=cut,
                        notes=["franchise"] + (["limit"] if cut else []) + (["ids_partial"] if any(f["ids_partial"] for f in listed) else []), via=via)


def relation_nature(relation: str, direction: str, kind: str | None, related_kind: str | None) -> str:
    """What a stored relation proves, from the kinds of the two works (the database has no `remake_of` rows: no source states one).

    - `adaptation_of_non_screen_work`: the work is based on something that is not a film or a series (a novel, a comic, a play, a game): an adaptation, by definition.
    - `based_on_screen_work`: a film or series based on another film or series: a remake, a reboot or a derived work, which the data does not tell apart.
    - `adapted_into_screen_work` (a novel and the film made from it) and `source_of_screen_work` (a film that another film is based on): the inverse direction, with the same limits; `order_in_series`: comes after/before, not a statement of sequel, prequel or reboot."""
    screen = ("film", "short", "tv_film", "series", "miniseries")
    if relation == "follows":
        return "order_in_series"
    if direction == "forward":
        return "adaptation_of_non_screen_work" if related_kind not in screen and kind in screen else "based_on_screen_work"
    return "adapted_into_screen_work" if kind not in screen and related_kind in screen else "source_of_screen_work"


def relations(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    res = resolve_work(session, request)
    if res.status != RESOLVED:
        return _unresolved(res, kind="work")
    rows = session.rows(*Q.relations_of(res.entity["work_id"], limit))
    listed = [{"relation": r["relation_label"], "direction": r["direction"], "work_id": r["related_work_id"], "title": r["related_title"],
               "kind": r["related_kind"], "year": r["related_year"], "nature": relation_nature(r["relation"], r["direction"], res.entity.get("kind"), r["related_kind"])} for r in rows]
    for i in range(0, len(listed), IDS_FOR_FIRST):  # the related works are in the catalogue: their IMDb/TMDb ids come from it (the poster cards are looked up by id)
        _with_ids(session, listed[i:i + IDS_FOR_FIRST])
    return _empty_or_ok(listed, "no_relation_recorded", subject={"kind": "work", **res.entity}, data={"relations": listed}, shown=len(listed),
                        truncated=len(rows) >= limit, notes=["relations"], via=res.via)


# ---- schema 3 only: ratings and provenance --------------------------------------------------------------------------------------
NOT_IN_THIS_DATABASE = "not_in_this_database"


def ratings(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    """Audience ratings and vote counts of one work, or (no work given) the best rated titles. Only the reconciled database has them."""
    if session.schema < 3:
        return OpResult(EMPTY, reason=NOT_IN_THIS_DATABASE)
    if any((request.title, request.work_id, request.imdb_id, request.tmdb_id, request.wikidata_id)):
        res = resolve_work(session, request)
        if res.status != RESOLVED:
            return _unresolved(res, kind="work")
        rows = session.rows(*Q.ratings_of(res.entity["work_id"]))
        listed = [{"source": r["source"], "audience": r["audience"], "rating": r["rating"], "scale_max": r["scale_max"], "votes": r["vote_count"], "as_of": r["as_of"]} for r in rows]
        return _empty_or_ok(listed, "no_rating_recorded", subject={"kind": "work", **res.entity}, data={"ratings": listed}, shown=len(listed), notes=["ratings"], via=res.via)
    min_votes = request.min_votes or 1000
    rows = session.rows(*Q.top_rated(request.type, request.year_from, request.year_to, min_votes, limit, request.original_language, parse_rating(request.rating) if request.rating else ()))
    listed = [{"work_id": r["work_id"], "title": r["title"], "year": r["year"], "kind": r["kind"], "rating": r["rating"], "scale_max": r["scale_max"], "votes": r["vote_count"]} for r in rows]
    _with_ids(session, listed)
    return _empty_or_ok(listed, "no_rated_title_in_catalogue", data={"ranking": listed, "min_votes": min_votes, **({"rating_filter": request.rating} if request.rating else {}), "as_of": rows[0]["as_of"] if rows else None}, shown=len(listed),
                        truncated=len(listed) >= limit, notes=["ratings", "ratings_ranking"] + ([] if request.type else ["ratings_mixed_types"]) + _language_notes(request) + (["rating_filter"] if request.rating else []) + (["limit"] if len(listed) >= limit else []))


def movielens(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    """The six lists of the old MovieLens tool, on the MovieLens tables of the v4 file: rankings, title search, tag search, mean per genre."""
    if not session.movielens:
        return OpResult(EMPTY, reason=NOT_IN_THIS_DATABASE)
    mode, min_ratings = request.ml_mode, request.min_votes or ML_MIN_RATINGS
    if mode == "genre_stats":
        rows = session.rows(*Q.ml_genre_stats(request.genre, request.year_from, request.year_to, min_ratings, limit))
        listed = [{"genre": r["genre"], "films": r["n_movies"], "avg_rating": r["avg_rating"], "ratings": r["n_ratings"]} for r in rows]
        return _empty_or_ok(listed, "no_genre_in_range", data={"mode": mode, "genres": listed, "scale_max": 5, "min_ratings": min_ratings}, shown=len(listed),
                            notes=["movielens", "movielens_genres", "movielens_films_only"])
    if mode in {"top_rated", "most_rated"}:
        rows = session.rows(*Q.ml_ranking("rating" if mode == "top_rated" else "count", request.genre, request.year_from, request.year_to, min_ratings, limit))
    elif mode == "by_title":
        rows = session.rows(*Q.ml_by_title(request.title or "", request.genre, request.year_from, request.year_to, limit))
    else:
        rows = session.rows(*Q.ml_by_tag(request.tag or "", request.genre, request.year_from, request.year_to, limit, request.type))
    listed = []
    for r in rows:
        item = {"work_id": r["work_id"], "imdb_id": r["imdb_id"], "title": r["title"] or normalize_title(r["ml_title"]), "year": r["year"], "kind": r["kind"], "avg_rating": r["avg_rating"],
                "ratings": r["n_ratings"], "genres": sorted((r["genres"] or "").split("|")) if r["genres"] else []}
        if r["status"] != "in_catalogue":
            item.update({"status": "excluded", "reason": r["reason"], "title": normalize_title(r["ml_title"])})
        if "tag_count" in r:
            item["tag_users"] = r["tag_count"]
        listed.append(item)
    return _empty_or_ok(listed, "no_movielens_film_found", data={"mode": mode, "movies": listed, "scale_max": 5, "min_ratings": min_ratings if mode in {"top_rated", "most_rated"} else None},
                        shown=len(listed), truncated=len(listed) >= limit, notes=["movielens", "movielens_genres"] + (["movielens_any_kind"] if mode == "by_tag" and not request.type else []) + (["limit"] if len(listed) >= limit else []))


def provenance(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    """Where the facts about a work or a person come from: every identifier (primary or alternative), the identification level, values that lost a priority
    decision, and identifiers that were suspected but NOT attached. Candidates and claims are information about the data, never facts about the film."""
    if session.schema < 3:
        return OpResult(EMPTY, reason=NOT_IN_THIS_DATABASE)
    has_work = any((request.title, request.work_id, request.imdb_id, request.tmdb_id)) or (request.wikidata_id and not request.person and not request.person_id)
    if has_work:
        res = resolve_work(session, request)
        kind, key = "work", "work_id"
    else:
        res = resolve_person(session, name=request.person, person_id=request.person_id, wikidata_id=request.wikidata_id, birth_year=request.birth_year)
        kind, key = "person", "person_id"
    if res.status != RESOLVED:
        return _unresolved(res, kind=kind)
    eid = res.entity[key]
    merged: list[dict[str, Any]] = []
    group = [eid]
    if kind == "person":  # a person merged into another is the same human: read the claims and candidates of the whole group
        merged = [{"merged_person_id": r["merged_entity_id"], "merged_name": r["merged_name"], "canonical_person_id": r["canonical_entity_id"], "reason": r["reason"]}
                  for r in session.rows(*Q.merged_into(eid))]
        group = sorted({eid, *[m["merged_person_id"] for m in merged], *[m["canonical_person_id"] for m in merged]})[:8]
    ids = [{"scheme": r["scheme"], "value": r["value"], "primary": bool(r["is_primary"])} for r in session.rows(*Q.ids_of_entity(eid))]
    claims = [{"field": r["field"], "value": r["value"], "source": r["source"], "source_ref": r["source_ref"]} for r in session.rows(*Q.claims_of(group, limit))]
    candidates = [{"scheme": r["scheme"], "value": r["value"], "tier": r["tier"], "evidence": r["evidence"]} for r in session.rows(*Q.candidates_of(group, limit))]
    data: dict[str, Any] = {"identifiers": ids, "claims": claims, "candidates_not_attached": candidates}
    if kind == "work":
        status = session.rows(*Q.status_of(eid))
        if status:
            data["identification"] = {"entry_route": status[0]["entry_route"], "identification": status[0]["identification"], "identity_level": status[0]["identity_level"],
                                      "completeness": status[0]["completeness"], "plot_status": status[0]["plot_status"]}
    else:
        data["merged_persons"] = merged
    shown = len(ids) + len(claims) + len(candidates)
    return OpResult(OK if shown or data.get("identification") else EMPTY, reason=None if shown else "no_provenance_recorded", subject={"kind": kind, **res.entity}, data=data,
                    shown=shown, truncated=len(claims) >= limit or len(candidates) >= limit, notes=["provenance"] + (["limit"] if len(claims) >= limit or len(candidates) >= limit else []), via=res.via)


def sql(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    text, params, normalized = normalize_award_equality(request.sql or "", list(request.params or []))
    result = session.query(text, params)
    rows = [dict(zip(result.columns, r)) for r in result.rows]
    return _empty_or_ok(rows, "no_rows", data={"columns": list(result.columns), "rows": rows}, shown=len(rows), truncated=result.truncated,
                        notes=["coverage"] + (["award_predicate_normalized"] if normalized else []) + (["limit"] if result.truncated else []))


_TITLE_YEAR = re.compile(r"^(?P<title>.+?)\s*\((?P<year>\d{4})\)\s*$")


def compare(request: CinemaSqlInput, session: Session, limit: int) -> OpResult:
    """2-5 works side by side. Each title is identified once (the only per-work cost); awards, ratings and external ids are then read for ALL of them with
    one `work_id IN (...)` query each, instead of the awards, ratings and card queries once per work."""
    resolved: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for text in request.titles or []:
        m = _TITLE_YEAR.match(text.strip())
        title, year = (m.group("title"), int(m.group("year"))) if m else (text.strip(), None)
        res = _resolve_work(session, request.model_copy(update={"operation": "find_work", "titles": None, "title": title, "year": year}))  # identity levels come with the batch below
        if res.status == RESOLVED:
            resolved.append({"requested": text, **res.entity})
        else:
            unresolved.append({"requested": text, "status": res.status, "reason": res.reason, "candidates": res.candidates[:5]})
    if not resolved:
        return OpResult(NOT_FOUND, reason="no_title_identified", data={"unresolved": unresolved})
    ids = [w["work_id"] for w in resolved]
    awards_by = {r["work_id"]: r for r in session.rows(*Q.awards_won_of_works(ids))}
    ratings_by: dict[int, list[dict[str, Any]]] = {}
    for r in session.rows(*Q.ratings_of_works(ids)):
        ratings_by.setdefault(r["work_id"], []).append({"source": r["source"], "audience": r["audience"], "rating": r["rating"], "scale_max": r["scale_max"],
                                                       "votes": r["vote_count"], "as_of": r["as_of"]})
    works = [{"requested": w["requested"], "work_id": w["work_id"], "title": w.get("title"), "year": w.get("year"), "kind": w.get("kind"), "runtime_min": w.get("runtime_min"),
              "awards_won": (awards_by.get(w["work_id"]) or {}).get("won", 0), "awards_nominated": (awards_by.get(w["work_id"]) or {}).get("nominated", 0),
              "ratings": ratings_by.get(w["work_id"], [])} for w in resolved]
    _with_ids(session, works)
    data: dict[str, Any] = {"works": works}
    if unresolved:
        data["unresolved"] = unresolved
    return _empty_or_ok(works, "no_title_identified", data=data, shown=len(works), notes=["compare", "ratings", "coverage"])


OPERATIONS: dict[str, Callable[[CinemaSqlInput, Session, int], OpResult]] = {
    "find_work": find_work, "work_card": work_card, "find_person": find_person, "filmography": filmography, "cast": cast, "crew": crew,
    "collaborations": collaborations, "awards": awards, "series": series, "companies": companies, "franchise": franchise, "relations": relations, "ratings": ratings, "movielens": movielens, "provenance": provenance, "sql": sql, "awards_ranking": awards_ranking, "compare": compare,
}
