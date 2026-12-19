"""The search itself: references, exclusions, penalty, optional LLM reorder. Pure functions over a `FilmIndex` and two callables
(`embed`, `reorder`), so every step is testable without the network."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from ...shared.text import norm, unit
from .index import Film, FilmIndex, in_restriction
from ...shared.years import exact_bounds, in_bounds
from .models import Signals

Embed = Callable[[list[str]], np.ndarray]
# (request, signals, cited titles, candidates) -> candidate indices, best first
Reorder = Callable[[str, Signals, list[str], list[Film]], list[int]]


@dataclass
class Settings:
    pool: int = 50
    penalty_lambda: float = 0.5
    max_genre_share: float = 0.08
    max_avoid_genres: int = 3
    rerank_pool: int = 40
    default_min_year: int | None = 1960     # the oldest films (silent era, 1907-1926 and so on) are skipped unless the request is about them; None = no floor
    min_similarity: float = 0.30            # candidates less similar than this to what is wanted are junk, not recommendations; 0 = no floor
    keep_top_dense: int = 2                 # the best candidates of the retrieval order the LLM may not push out of the final list on its own...
    keep_margin: float = 0.05               # ...when they are this close (cosine) to the best one; 0 keeps the LLM order as is


@dataclass
class Context:
    signals: Signals
    P: np.ndarray
    negatives: list[np.ndarray]
    cited: list[dict]
    franchise_ids: set[str]
    franchise_names: list[str]
    avoid_genre_terms: list[str]
    dropped_genre_terms: list[dict] = field(default_factory=list)
    references: list[dict] = field(default_factory=list)


@dataclass
class Output:
    films: list[Film]
    pool: list[Film]                    # the wide candidate list in the order of the final scoring, before the reorder
    reordered: list[Film]               # the candidates the LLM reordered (empty without reorder)
    context: Context
    engine: str
    notes: dict = field(default_factory=dict)     # what the default quality floors removed


def build_context(index: FilmIndex, embed: Embed, s: Signals, settings: Settings, forced_genres: tuple[str, ...] = ()) -> Context:
    """`forced_genres`: genres the user explicitly asked to leave (a replacement of a title "with another genre"): they skip the `too_wide` guard, which protects against a parser guess, not against the user's own words."""
    texts = [s.positive_it, *s.avoid_descriptions_it]
    vecs = embed(texts)
    positives, negatives = [vecs[0]], list(vecs[1:])
    cited, refs, franchise_ids, pending = [], [], set(), []
    for role, titles in (("like", s.like_titles), ("avoid", s.avoid_titles)):
        for r in titles:
            f = index.resolve(r.title_it, r.title_original, r.year)
            cited.append({"keys": {norm(r.title_it), norm(r.title_original)} - {""}, "year": r.year, "point_id": f.point_id if f else None,
                          "title": r.title_original or r.title_it})
            entry = {"title": r.title_original or r.title_it, "year": r.year, "role": role,
                     "status": "resolved" if f else "described", "source": "index" if f else "description",
                     "matched_title": f.title if f else None}
            refs.append(entry)
            if f is not None:
                (positives if role == "like" else negatives).append(unit(f.vector))
                franchise_ids |= set(f.franchise_ids)
            else:
                pending.append((role, r.summary_it))
    if pending:
        for (role, _), v in zip(pending, embed([t for _, t in pending])):
            (positives if role == "like" else negatives).append(unit(v))
    for name in s.avoid_franchise_names:
        f = index.resolve(name, name, None)
        if f:
            franchise_ids |= set(f.franchise_ids)
    P = unit(np.mean([unit(v) for v in positives], axis=0))
    keep = {norm(g) for g in s.keep_genres_it}
    terms, dropped = [], []
    for t in s.avoid_genres_it:
        tn = norm(t)
        if not tn or any(tn in k or k in tn for k in keep):
            dropped.append({"term": t, "reason": "also_wanted"})
        elif t in forced_genres:
            terms.append(t)
        elif len(terms) >= settings.max_avoid_genres:
            dropped.append({"term": t, "reason": "too_many"})
        elif index.genre_share(t) > settings.max_genre_share:
            dropped.append({"term": t, "reason": "too_wide"})
        else:
            terms.append(t)
    return Context(s, P, negatives, cited, franchise_ids, [n for n in s.avoid_franchise_names if norm(n)], terms, dropped, refs)


def is_cited(f: Film, ctx: Context) -> bool:
    keys = {norm(f.title), norm(f.original_title)} - {""}
    for c in ctx.cited:
        if c["point_id"] == f.point_id or (keys & c["keys"] and (not c["year"] or not f.year or abs(f.year - c["year"]) <= 1)):
            return True
    return False


def franchise_hit(f: Film, ctx: Context) -> bool:
    if set(f.franchise_ids) & ctx.franchise_ids:
        return True
    titles = [t for t in (norm(f.title), norm(f.original_title)) if t]
    for n in ctx.franchise_names:
        words = norm(n).split()
        pat = r"\b" + r"\s+".join(w + ("s?" if i == len(words) - 1 else "") for i, w in enumerate(words)) + r"\b"
        if any(re.search(pat, t) for t in titles):
            return True
    return False


def genre_or_format_hit(f: Film, ctx: Context) -> bool:
    gs = [norm(g) for g in f.genres]
    if any(norm(t) in g for t in ctx.avoid_genre_terms for g in gs):
        return True
    bad = set(ctx.signals.avoid_formats)
    return bool(bad and f.work_format and (f.work_format in bad or ("series" in bad and f.work_format == "tv_related")))


def penalised(pool: list[Film], ctx: Context, lam: float) -> list[Film]:
    if not ctx.negatives or not pool:
        return pool
    M = np.stack([unit(f.vector) for f in pool])
    sc = M @ ctx.P - lam * np.max(M @ np.stack(ctx.negatives).T, axis=1)
    out = []
    for i in np.argsort(-sc):
        pool[i].score = float(sc[i])
        out.append(pool[i])
    return out


def default_floor_applies(sg: Signals, restrict: dict | None) -> bool:
    """The default quality floors (oldest films, junk similarity) apply when the user did not ask for something that makes them wrong: old films, a year or a
    person (a director's or an actor's career spans eras), or a confined list."""
    return not (restrict or sg.historical_ok or sg.year_from is not None or sg.year_to is not None or sg.directors or sg.actors or sg.rare_terms)


def restore_dense_leaders(ranked: list[Film], head: list[Film], k: int, settings: Settings) -> int:
    """Coherence check on the LLM reorder (in place on `ranked`): a film among the best `keep_top_dense` of the retrieval order, as similar
    to the request as the best one (within `keep_margin`), is not left out of the first `k` by the LLM alone (it ranked on fame what the
    request asked on plot: "Toc Toc", a psychological-test comedy, fell out). It takes the last visible place. Returns how many were restored."""
    if not settings.keep_top_dense or not settings.keep_margin or k >= len(ranked) or not head:
        return 0
    best = max(f.score for f in head)
    restored = 0
    for leader in head[:settings.keep_top_dense]:
        if leader.score < best - settings.keep_margin or any(leader is f for f in ranked[:k]):
            continue
        # swap with the last visible film that is not itself a leader
        for pos in range(k - 1, -1, -1):
            if not any(ranked[pos] is h for h in head[:settings.keep_top_dense]):
                at = next(i for i, f in enumerate(ranked) if f is leader)
                ranked[pos], ranked[at] = ranked[at], ranked[pos]
                restored += 1
                break
    return restored


def search(index: FilmIndex, embed: Embed, signals: Signals, request: str, *, k: int, settings: Settings,
           reorder: Reorder | None = None, restrict: dict | None = None, exclude: dict | None = None) -> Output:
    """`exclude` = works the user was already shown (set by the orchestrator, same shape as `restrict`): never returned again."""
    year_from, year_to = exact_bounds(request, signals.year_from, signals.year_to)
    if (year_from, year_to) != (signals.year_from, signals.year_to):
        signals = signals.model_copy(update={"year_from": year_from, "year_to": year_to})
    ctx = build_context(index, embed, signals, settings, tuple((exclude or {}).get("avoid_genres") or ()))
    floors = default_floor_applies(signals, restrict)
    flt = index.positive_filter(signals, restrict, min_year=settings.default_min_year if floors else None)
    raw = index.search(ctx.P, limit=settings.pool, flt=flt)
    if restrict:
        raw = [f for f in raw if in_restriction(f, restrict)]
    if signals.year_from is not None or signals.year_to is not None:   # the same bounds as the Qdrant filter, checked on what came back
        raw = [f for f in raw if in_bounds(f.year, signals.year_from, signals.year_to)]
    for f in raw:       # the retrieval similarity, kept for the trace
        f.score = float(f.vector @ ctx.P)
    notes: dict = {}
    if floors and settings.min_similarity:
        low = [f for f in raw if f.score < settings.min_similarity]
        if low:
            raw = [f for f in raw if f.score >= settings.min_similarity]
            notes["below_similarity_floor"] = len(low)
    if exclude:
        shown = [f for f in raw if in_restriction(f, exclude)]
        if shown:
            raw = [f for f in raw if not in_restriction(f, exclude)]
            notes["already_shown_removed"] = len(shown)
    kept = [f for f in raw if not is_cited(f, ctx) and not franchise_hit(f, ctx) and not genre_or_format_hit(f, ctx)]
    pool = penalised(kept, ctx, settings.penalty_lambda)
    if reorder is None or len(pool) <= 1:
        return Output(pool[:k], pool, [], ctx, "penalty", notes)
    head = pool[:settings.rerank_pool]
    try:
        order = reorder(request, signals, [c["title"] for c in ctx.cited], head)
    except Exception:  # noqa: BLE001  (the LLM is an improvement, not a requirement: keep the penalty order)
        return Output(pool[:k], pool, [], ctx, "penalty_after_error", notes)
    seen, ranked = set(), []
    for i in order:
        if 0 <= i < len(head) and i not in seen:
            seen.add(i)
            ranked.append(head[i])
    ranked += [head[i] for i in range(len(head)) if i not in seen]
    restored = restore_dense_leaders(ranked, head, k, settings)
    if restored:
        notes["reorder_leaders_restored"] = restored
    return Output(ranked[:k], pool, ranked, ctx, "llm_request", notes)
