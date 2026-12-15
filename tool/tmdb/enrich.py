"""Complete RAG results with TMDb metadata for the movies the RAG selected.

The RAG decides which movies are relevant; this module only looks up the selected
candidates (the final, reranked chunks, at most `max_candidates`, in RAG order) and
attaches what TMDb returns for each of them. Chunks and their ranking are never changed.

A candidate gets metadata only when the TMDb movie matches it: same title or original
title (case, spaces and punctuation ignored; never a title merely contained in the other)
and, when the RAG year is known, a TMDb year within ±1. The lookup runs with
`strict_identity`, so several equally good TMDb matches are refused instead of ranked by
popularity. The search itself has no year filter (`year_after_search`): a candidate costs
two calls (search + details) even when the corpus year is off by one; the year-filtered
search is only the fallback. A movie TMDb knows under another title is accepted only if the RAG title is
one of that same work's translated or alternative titles (see `operations/resolve.py`),
the year matches and, when both casts are known, at least one actor is shared; such rows
say `matched_by: alternative_title`. Otherwise its status says why (`unverified`,
`not_found`, `skipped`, `error`) and nothing is attributed. Lookups run in English (`REFERENCE_LANGUAGE`) because corpus titles are
English. One `CallBudget` per enrichment: in a `rag_search` turn `tmdb_search` does not
run, so the TMDb budget stays per turn.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from .budget import CallBudget
from .errors import TmdbConfigError
from .models.enums import ExternalSource, TmdbOperation
from .models.requests import TmdbRequest
from .models.results import Entity, RequestOutcome
from .operations.resolve import ALTERNATIVE_TITLE_MATCH, YEAR_FROM_RELEASE_DATES
from .normalize.common import clean_text, normalize_name, positive_minutes, truncate, year_of
from .runner import run_requests
from .settings import REFERENCE_LANGUAGE
from .tool import TmdbTool
from .trace import build_tmdb_trace, tmdb_cards

ENRICHMENT_KEY = "tmdb_enrichment"
OVERVIEW_CHARS = 400
_SKIPPED_ERRORS = {"call_limit_reached", "rate_limited"}


@dataclass(frozen=True)
class Candidate:
    rank: int
    title: str
    year: int | None
    # Actor names from the corpus metadata (";"-separated in the chunk), when present.
    cast: tuple[str, ...] = ()
    # IMDb id of the film index (`rag.backend = "wikipedia"`): identity without any title search.
    imdb_id: str | None = None


def select_candidates(chunks: list[Any], max_candidates: int) -> list[Candidate]:
    """Distinct (title, year) of the final chunks, in RAG order; chunks without a title are skipped."""
    seen: set[tuple[str, int | None]] = set()
    selected: list[Candidate] = []
    for chunk in chunks:
        if len(selected) >= max_candidates:
            break
        if not isinstance(chunk, dict):
            continue
        title = clean_text(chunk.get("title"))
        if not title:
            continue
        year = year_of(str(chunk.get("release_year") or chunk.get("release_date") or ""))
        key = (normalize_name(title), year)
        if key in seen:
            continue
        seen.add(key)
        cast = tuple(name.strip() for name in str(chunk.get("cast") or "").split(";") if name.strip())
        imdb = chunk.get("imdb_id") if isinstance(chunk.get("imdb_id"), str) else None
        selected.append(Candidate(rank=len(selected) + 1, title=title, year=year, cast=cast, imdb_id=imdb))
    return selected


IMDB_TITLE_ID = re.compile(r"tt\d{7,9}")


def metadata_candidates(metadata: Any, limit: int = 200) -> list[dict[str, Any]]:
    """Works with an IMDb title id found anywhere in a tool's `metadata` (cinema_sql lists, OMDb, Wikidata, TVmaze), in reading order.

    A dict counts when it has an `imdb_id` of the form `tt...` and a title (`title`, or `name` for TVmaze); the year comes from `year`,
    `release_year` or `premiered`. The id is the identity, as for the film index: nothing is searched by title.
    """
    found: dict[str, dict[str, Any]] = {}

    def walk(node: Any) -> None:
        if len(found) >= limit:
            return
        if isinstance(node, dict):
            imdb = node.get("imdb_id")
            title = node.get("title") if isinstance(node.get("title"), str) else node.get("name")
            if isinstance(imdb, str) and IMDB_TITLE_ID.fullmatch(imdb) and isinstance(title, str) and title.strip():
                year = node.get("year") or node.get("release_year") or node.get("premiered")
                found.setdefault(imdb, {"title": title, "release_year": str(year or ""), "imdb_id": imdb})
            for key, value in node.items():
                if key != ENRICHMENT_KEY:
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(metadata)
    return list(found.values())


def titles_match(wanted: str, entity: Entity) -> bool:
    """Same title or original title; "The Sinner" never matches "The Sinners"."""
    target = normalize_name(wanted)
    names = {normalize_name(entity.title), normalize_name(entity.original_title)} - {""}
    return bool(target) and target in names


def casts_overlap(candidate_cast: tuple[str, ...], entity: Entity) -> bool | None:
    """True/False when both casts are known, None when one of them is missing."""
    tmdb_cast = {normalize_name(name) for name in entity.essentials.get("top_cast") or []} - {""}
    corpus_cast = {normalize_name(name) for name in candidate_cast} - {""}
    if not tmdb_cast or not corpus_cast:
        return None
    return bool(tmdb_cast & corpus_cast)


def years_match(candidate_year: int | None, entity_year: int | None) -> bool:
    """A known RAG year must be confirmed by a TMDb year within ±1; no RAG year, no check."""
    if candidate_year is None:
        return True
    return entity_year is not None and abs(candidate_year - entity_year) <= 1


def _metadata(entity: Entity) -> dict[str, Any]:
    essentials = entity.essentials
    values = {
        "title": entity.title,
        "original_title": entity.original_title,
        "year": entity.year,
        "directors": essentials.get("directors"),
        "top_cast": essentials.get("top_cast"),
        "overview": truncate(essentials.get("overview"), OVERVIEW_CHARS),
        "runtime_minutes": positive_minutes(essentials.get("runtime_minutes")),
        "genres": entity.genres,
        "tmdb_vote_average": essentials.get("vote_average"),
        "tmdb_vote_count": essentials.get("vote_count"),
        "tmdb_url": essentials.get("tmdb_url"),
    }
    return {key: value for key, value in values.items() if value not in (None, "", [], {})}


def _candidate_result(candidate: Candidate, outcome: RequestOutcome | None) -> dict[str, Any]:
    row: dict[str, Any] = {"rank": candidate.rank, "rag_title": candidate.title, "rag_year": candidate.year}
    if outcome is None:
        return {**row, "status": "error", "reason": "invalid_request"}
    if outcome.error:
        if outcome.error == "not_found":
            return {**row, "status": "not_found"}
        if outcome.error == "unverified_match":
            reason = outcome.notes[0] if outcome.notes else "unverified_match"
            return {**row, "status": "unverified", "reason": reason}
        if outcome.error in _SKIPPED_ERRORS:
            return {**row, "status": "skipped", "reason": outcome.error}
        return {**row, "status": "error", "reason": outcome.error}
    entity = next(iter(outcome.entities), None)
    if entity is None:
        return {**row, "status": "not_found"}
    # The resolver may have confirmed the year with a secondary TMDb release date.
    if YEAR_FROM_RELEASE_DATES not in outcome.notes and not years_match(candidate.year, entity.year):
        return {**row, "status": "unverified", "reason": "year_mismatch"}
    if ALTERNATIVE_TITLE_MATCH in outcome.notes:
        # Weaker evidence than an exact title: a known cast must confirm the identity.
        if casts_overlap(candidate.cast, entity) is False:
            return {**row, "status": "unverified", "reason": "cast_mismatch"}
        return {**row, "status": "matched", "matched_by": "alternative_title", "tmdb": _metadata(entity),
                **({"year_note": "release_date"} if YEAR_FROM_RELEASE_DATES in outcome.notes else {})}
    if not titles_match(candidate.title, entity):
        return {**row, "status": "unverified", "reason": "title_mismatch"}
    return {**row, "status": "matched", "tmdb": _metadata(entity),
            **({"year_note": "release_date"} if YEAR_FROM_RELEASE_DATES in outcome.notes else {})}


def _rag_title_forms(title: str) -> list[str]:
    """The film index title as it is and without its disambiguation suffix ("Relic (film 2020)" -> "Relic")."""
    plain = re.sub(r"\s*\((?:film|serie|serie televisiva)[^)]*\)\s*$", "", title).strip()
    return list(dict.fromkeys(form for form in (title, plain) if form))


def _outcome_of_the_title(outcome: RequestOutcome, title: str) -> RequestOutcome:
    """The outcome narrowed to the entity whose title or original title is one of the forms of `title`; unchanged when none is, or when there is only one."""
    if len(outcome.items) < 2:
        return outcome
    forms = {normalize_name(form) for form in _rag_title_forms(title)} - {""}
    for entity in outcome.items:
        if forms & ({normalize_name(entity.title), normalize_name(entity.original_title)} - {""}):
            return outcome.model_copy(update={"items": [entity]})
    return outcome


def _attach(tool_result: dict[str, Any], enrichment: dict[str, Any], trace: list[dict[str, Any]]) -> dict[str, Any]:
    """Copy of the result with the enrichment in `metadata` and the calls in `trace`; chunks untouched."""
    return {
        **tool_result,
        "metadata": {**(tool_result.get("metadata") or {}), ENRICHMENT_KEY: enrichment},
        "trace": [*(tool_result.get("trace") or []), *trace],
    }


@dataclass(kw_only=True)
class TmdbRagEnricher:
    """Adds TMDb metadata (title, year, director, cast, overview…) to the movies the RAG selected."""

    tool: TmdbTool
    max_candidates: int
    # True with the film index: only the films the RAG RETURNED, by IMDb id (`/find`, one call each), for the poster and the TMDb id.
    # A film without an IMDb id is skipped; there is never a search by title, and nothing is attributed on a title match.
    by_imdb_only: bool = False
    # With a number, the lookups draw on their OWN budget of that many calls per enrichment (poster cards must not compete with `tmdb_search`).
    poster_calls: int | None = None
    # True for the tools that return no chunks (cinema_sql, OMDb, Wikidata, TVmaze): the candidates are the works with an IMDb id in `metadata`.
    from_metadata: bool = False

    def enrich(self, *, tool_result: dict[str, Any]) -> dict[str, Any]:
        # the film index returns `chunks`; the series search returns no chunks (they would reach the prompt) and lists its identified results in `enrich_candidates`
        rows_in = tool_result.get("chunks") or tool_result.get("enrich_candidates") or []
        if not rows_in and self.from_metadata:
            rows_in = metadata_candidates(tool_result.get("metadata"))
        candidates = select_candidates(rows_in, self.max_candidates)
        if not candidates:
            return tool_result
        try:
            credentials = self.tool._credentials()
        except TmdbConfigError as exc:
            rows = [{"rank": c.rank, "rag_title": c.title, "rag_year": c.year, "status": "skipped", "reason": exc.code} for c in candidates]
            return _attach(tool_result, {"source": "TMDb", "status": "error", "error": exc.code, "candidates": rows}, [])

        # The orchestrator puts the turn id in the result so the enrichment shares the turn budget.
        ctx = self.tool.new_context(
            credentials,
            api_language=REFERENCE_LANGUAGE,
            turn_id=tool_result.get("turn_id"),
            budget=CallBudget(self.poster_calls) if self.poster_calls else None,
        )
        ctx.strict_identity = True
        ctx.year_after_search = True
        if self.by_imdb_only:
            ctx.skip_genre_names = True  # poster and TMDb id only: the genres come from the film index
            return self._enrich_by_imdb(tool_result, candidates, ctx)
        requests: list[TmdbRequest] = []
        positions: list[int | None] = []
        for candidate in candidates:
            try:
                requests.append(
                    TmdbRequest(operation=TmdbOperation.movie_details, title=candidate.title[:200], year=candidate.year)
                )
                positions.append(len(requests) - 1)
            except ValidationError:
                positions.append(None)
        outcomes = run_requests(ctx, requests) if requests else []
        rows = [
            _candidate_result(candidate, outcomes[position] if position is not None else None)
            for candidate, position in zip(candidates, positions)
        ]
        matched = sum(row["status"] == "matched" for row in rows)
        enrichment = {
            "source": "TMDb",
            "language": REFERENCE_LANGUAGE,
            "status": "ok" if matched == len(rows) else "partial" if matched else "none",
            "candidates": rows,
        }
        # Cards only for the verified matches: an unverified TMDb result is not the RAG film.
        matched_outcomes = [
            outcomes[position]
            for row, position in zip(rows, positions)
            if row["status"] == "matched" and position is not None
        ]
        return _attach(
            tool_result, enrichment, build_tmdb_trace(ctx.recorder.calls, [], tmdb_cards(matched_outcomes))
        )

    def _enrich_by_imdb(self, tool_result: dict[str, Any], candidates: list[Candidate], ctx: Any) -> dict[str, Any]:
        requests: list[TmdbRequest] = []
        positions: list[int | None] = []
        for candidate in candidates:
            try:
                if not candidate.imdb_id:
                    raise ValueError("no imdb id")
                requests.append(TmdbRequest(operation=TmdbOperation.find_by_external_id, external_id=candidate.imdb_id,
                                            external_source=ExternalSource.imdb))
                positions.append(len(requests) - 1)
            except (ValidationError, ValueError):
                positions.append(None)
        outcomes = run_requests(ctx, requests) if requests else []
        rows = []
        cards_from = []
        aliases: dict[int, list[str]] = {}  # TMDb id -> the title(s) of the film index (Italian), so a card is found when the answer uses them
        for candidate, position in zip(candidates, positions):
            row: dict[str, Any] = {"rank": candidate.rank, "rag_title": candidate.title, "rag_year": candidate.year}
            outcome = outcomes[position] if position is not None else None
            if outcome is None:
                rows.append({**row, "status": "skipped", "reason": "no_imdb_id"})
            elif outcome.error:
                rows.append({**row, "status": "skipped" if outcome.error in _SKIPPED_ERRORS else "error", "reason": outcome.error})
            elif not outcome.items:
                rows.append({**row, "status": "not_found"})
            else:
                # An IMDb id can come back as a movie and a series (or a stray record): take the one that has the candidate's title.
                outcome = _outcome_of_the_title(outcome, candidate.title)
                # The reference the web lists read ("TMDb movie/NNN"): without it the model has no id to point to and no poster card is built.
                entity = outcome.items[0]
                rows.append({**row, "status": "matched", "matched_by": "imdb_id", "tmdb_ref": f"TMDb {entity.kind}/{entity.tmdb_id}"})
                cards_from.append(outcome)
                aliases[entity.tmdb_id] = _rag_title_forms(candidate.title)
        matched = sum(row["status"] == "matched" for row in rows)
        enrichment = {"source": "TMDb", "mode": "imdb", "status": "ok" if matched == len(rows) else "partial" if matched else "none", "candidates": rows}
        cards = [{**card, "aliases": aliases[card["id"]]} if card.get("id") in aliases else card for card in tmdb_cards(cards_from)]
        return _attach(tool_result, enrichment, build_tmdb_trace(ctx.recorder.calls, [], cards))


MAX_TITLE_REFS = 6
TITLE_SOURCE = "title"
# `kind` of the works a title lookup may resolve (cinema_sql and Wikidata vocabularies); books, comics and games have no TMDb card.
_FILM_KINDS = {"film", "short", "tv_film", "movie"}
_TV_KINDS = {"series", "miniseries", "tv"}


def cited_works_without_id(results: list[Any], answer: str, limit: int = MAX_TITLE_REFS) -> list[dict[str, Any]]:
    """Works of the tools' `metadata` (relations of cinema_sql or Wikidata, filmographies...) that have a title, a film or series `kind` and NO IMDb/TMDb id,
    and whose title the answer names as whole words. They become title references (the year of the record, when it has one, goes with them): the
    lookup runs only for what the user is told about, never for the whole list a tool returned."""
    said = f" {normalize_name(answer)} "
    found: dict[tuple[str, str, int | None], dict[str, Any]] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            kind, title = node.get("kind"), node.get("title")
            if isinstance(title, str) and kind in _FILM_KINDS | _TV_KINDS and not node.get("imdb_id") and not node.get("tmdb_id"):
                name = normalize_name(title)
                if name and f" {name} " in said:
                    year = node.get("year")
                    year = int(year) if isinstance(year, (int, str)) and str(year)[:4].isdigit() and len(str(year)) >= 4 else None
                    media = "tv" if kind in _TV_KINDS else "movie"
                    found.setdefault((media, name, year), {"source": TITLE_SOURCE, "media_type": media, "title": title, "year": year, "quote": title, "reason": ""})
            for key, value in node.items():
                if key != ENRICHMENT_KEY:
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for result in results:
        walk((result or {}).get("metadata") if isinstance(result, dict) else None)
    return list(found.values())[:limit]


def resolve_title_refs(tool: TmdbTool, raw_lists: list[Any], *, poster_calls: int, turn_id: str | None = None, extra: list[dict[str, Any]] | None = None) -> tuple[list[Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Turn the `source: "title"` references of the final answer (works the model cites from its own knowledge) into TMDb references.

    Each distinct title is looked up once (`movie_details`/`tv_details` with `strict_identity` and `year_after_search`, like the title
    mode above) on its own budget of `poster_calls`; it becomes a `tmdb` reference only if the title matches and a given year is within
    ±1 (`_candidate_result`). Anything else is dropped: a card is never made from a guess. Returns `(lists, trace, rows)`: the lists
    with every title reference replaced or removed, the trace with the poster cards (the TMDb record carries the model's title as alias, so the
    web lists find it in the answer), and one status row per title for the `posters` step. The lists are returned untouched when they hold no title reference.
    `extra` adds title references that are not in the lists (same lookup, same budget and cap: the model's own come first); their cards reach the lists through the
    answer scan, never as a list of their own.
    """
    wanted: dict[tuple[str, str, int | None], dict[str, Any]] = {}
    for web_list in raw_lists if isinstance(raw_lists, list) else []:
        for item in web_list.get("items", []) if isinstance(web_list, dict) else []:
            if isinstance(item, dict) and item.get("source") == TITLE_SOURCE and isinstance(item.get("title"), str):
                year = item.get("year") if isinstance(item.get("year"), int) else None
                wanted.setdefault((item.get("media_type"), normalize_name(item["title"]), year), item)
    for item in extra or []:  # works of the tools' results the answer names, without any id (`cited_works_without_id`); they never change the lists
        wanted.setdefault((item["media_type"], normalize_name(item["title"]), item.get("year")), item)
    if not wanted:
        return raw_lists, [], []
    todo = list(wanted.items())[:MAX_TITLE_REFS]
    rows: list[dict[str, Any]] = [{"rag_title": item["title"], "rag_year": key[2], "status": "skipped", "reason": "too_many"} for key, item in list(wanted.items())[MAX_TITLE_REFS:]]
    resolved: dict[tuple[str, str, int | None], dict[str, Any]] = {}
    calls: list[dict[str, str]] = []
    try:
        credentials = tool._credentials()
        ctx = tool.new_context(credentials, api_language=REFERENCE_LANGUAGE, turn_id=turn_id, budget=CallBudget(poster_calls))
        ctx.strict_identity = True
        ctx.year_after_search = True
        requests: list[TmdbRequest] = []
        positions: list[int | None] = []
        for key, item in todo:
            try:
                operation = TmdbOperation.tv_details if key[0] == "tv" else TmdbOperation.movie_details
                requests.append(TmdbRequest(operation=operation, title=item["title"][:200], year=key[2]))
                positions.append(len(requests) - 1)
            except ValidationError:
                positions.append(None)
        outcomes = run_requests(ctx, requests) if requests else []
        calls = list(ctx.recorder.calls)
        for (key, item), position in zip(todo, positions):
            outcome = outcomes[position] if position is not None else None
            row = _candidate_result(Candidate(rank=0, title=item["title"], year=key[2]), outcome)
            status = {k: row[k] for k in ("status", "reason") if k in row}
            cards = tmdb_cards([outcome]) if outcome is not None and row["status"] == "matched" else []
            if cards:
                resolved[key] = {**cards[0], "aliases": _rag_title_forms(item["title"])}
            rows.append({"rag_title": item["title"], "rag_year": key[2], **status})
    except Exception as exc:  # no key, no network: the cards of this turn just stay as they are
        rows.extend({"rag_title": item["title"], "rag_year": key[2], "status": "skipped", "reason": getattr(exc, "code", "error")} for key, item in todo)
    out: list[Any] = []
    for web_list in raw_lists:
        items = []
        for item in web_list.get("items", []):
            if item.get("source") != TITLE_SOURCE:
                items.append(item)
                continue
            card = resolved.get((item.get("media_type"), normalize_name(str(item.get("title"))), item.get("year") if isinstance(item.get("year"), int) else None))
            if card:
                items.append({"source": "tmdb", "media_type": card["media_type"], "id": card["id"], "quote": item.get("quote", ""), "reason": item.get("reason", "")})
        out.append({**web_list, "items": items})
    trace = build_tmdb_trace(calls, [], list(resolved.values())) if resolved else []
    return out, trace, rows
