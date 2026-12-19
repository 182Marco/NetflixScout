"""Read-only access to the film collection in Qdrant."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
from qdrant_client import QdrantClient, models

from ...shared.text import norm, unit
from .models import Signals


@dataclass
class Film:
    point_id: str
    film_id: str | None
    title: str
    original_title: str | None
    year: int | None
    genres: list[str]
    plot: str
    directors: list[str] = field(default_factory=list)
    cast: list[str] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    duration_minutes: int | None = None
    imdb_id: str | None = None
    wikipedia_url: str | None = None
    franchise_ids: list[str] = field(default_factory=list)
    work_format: str | None = None
    unverified: bool = False
    score: float = 0.0
    vector: np.ndarray | None = field(default=None, repr=False)

    def label(self) -> str:
        return self.title + (f" ({self.year})" if self.year else "")


def film_from_point(pt) -> Film:
    p = pt.payload or {}
    vec = unit(pt.vector) if getattr(pt, "vector", None) is not None else None
    return Film(
        str(pt.id), p.get("film_id"), p.get("title", ""), p.get("original_title"), p.get("year"), list(p.get("genres") or []),
        p.get("synopsis", ""), [d.get("name") for d in p.get("director") or [] if d.get("name")],
        [a.get("name") for a in (p.get("actors") or [])[:8] if a.get("name")], list(p.get("country") or []), p.get("duration_minutes"),
        p.get("imdb_id"), p.get("wikipedia_url"), list(p.get("franchise_ids") or []), p.get("work_format"), bool(p.get("unverified")),
        float(getattr(pt, "score", 0) or 0), vec)


def restriction_filter(restrict: dict) -> models.Filter:
    """Films whose IMDb id is listed OR whose normalised title (Italian or original) is listed; the year is checked afterwards (`in_restriction`)."""
    ids = [str(i) for i in restrict.get("imdb_ids") or [] if i]
    names = sorted({n for t in restrict.get("titles") or [] for n in (norm(t.get("title") or ""), norm(t.get("original_title") or "")) if n})
    should = ([models.FieldCondition(key="imdb_id", match=models.MatchAny(any=ids))] if ids else []) + (
        [models.FieldCondition(key="title_norm", match=models.MatchAny(any=names)), models.FieldCondition(key="original_title_norm", match=models.MatchAny(any=names))] if names else [])
    # nothing to match = nothing may match (a filter on an impossible id), never the whole catalogue
    return models.Filter(should=should) if should else models.Filter(must=[models.FieldCondition(key="imdb_id", match=models.MatchValue(value="__none__"))])


def in_restriction(film: "Film", restrict: dict) -> bool:
    """The exact check after Qdrant: the IMDb id is listed, or a listed title matches with a year within one (a homonym of another year is not the film)."""
    if film.imdb_id and film.imdb_id in {str(i) for i in restrict.get("imdb_ids") or []}:
        return True
    mine = {norm(film.title), norm(film.original_title)} - {""}
    for t in restrict.get("titles") or []:
        if mine & ({norm(t.get("title") or ""), norm(t.get("original_title") or "")} - {""}):
            year = t.get("year")
            if not year or not film.year or abs(film.year - year) <= 1:
                return True
    return False


class FilmIndex:
    def __init__(self, *, url: str, collection: str, client: QdrantClient | None = None, timeout: float = 30.0):
        self.collection = collection
        self.client = client or QdrantClient(url=url, timeout=timeout)
        self._genre_labels: dict[str, int] | None = None

    def count(self) -> int:
        return self.client.count(self.collection, exact=True).count

    def search(self, vector, *, limit: int, flt: models.Filter | None = None, with_vectors: bool = True) -> list[Film]:
        r = self.client.query_points(self.collection, query=[float(x) for x in vector], limit=limit, query_filter=flt,
                                     with_payload=True, with_vectors=with_vectors)
        return [film_from_point(p) for p in r.points]

    def resolve(self, title_it: str, title_original: str, year: int | None) -> Film | None:
        """The film a title names in the index, or None (the reference is not in the catalogue)."""
        cands = sorted({norm(title_it), norm(title_original)} - {""})
        if not cands:
            return None
        flt = models.Filter(should=[models.FieldCondition(key="title_norm", match=models.MatchAny(any=cands)),
                                    models.FieldCondition(key="original_title_norm", match=models.MatchAny(any=cands))])
        pts, _ = self.client.scroll(self.collection, scroll_filter=flt, limit=30, with_payload=True, with_vectors=True)
        films = [film_from_point(p) for p in pts]
        if year:
            near = [f for f in films if f.year and abs(f.year - year) <= 1]
            return near[0] if near else None
        exact = [f for f in films if {norm(f.title), norm(f.original_title)} & set(cands)]
        pool = exact or films
        return sorted(pool, key=lambda f: f.year or 9999)[0] if pool else None

    def positive_filter(self, sg: Signals, restrict: dict | None = None, *, min_year: int | None = None) -> models.Filter | None:
        """Filters the request states, evaluated by Qdrant: wanted ones (`must`) and excluded countries (`must_not`), never part of the embedded text.
        `restrict` (set by the orchestrator, see `restriction_filter`) confines the search to given films. `min_year` is the default floor of the caller
        (the oldest films are skipped unless the request is about old films or names a year); an explicit `year_from` of the request wins over it."""
        must = []
        if restrict:
            must.append(restriction_filter(restrict))
        year_from = sg.year_from if sg.year_from is not None else min_year
        if year_from is not None or sg.year_to is not None:
            must.append(models.FieldCondition(key="year", range=models.Range(gte=year_from, lte=sg.year_to)))
        if sg.countries:
            must.append(models.FieldCondition(key="country", match=models.MatchAny(any=list(sg.countries))))
        if sg.directors:
            must.append(models.FieldCondition(key="director_names_norm", match=models.MatchAny(any=[norm(d) for d in sg.directors])))
        if sg.actors:
            must.append(models.FieldCondition(key="actor_names_norm", match=models.MatchAny(any=[norm(a) for a in sg.actors])))
        for term in sg.rare_terms:
            must.append(models.FieldCondition(key="synopsis", match=models.MatchText(text=term)))
        must_not = [models.FieldCondition(key="country", match=models.MatchAny(any=list(sg.avoid_countries)))] if sg.avoid_countries else []
        return models.Filter(must=must or None, must_not=must_not or None) if (must or must_not) else None

    def genre_share(self, term: str) -> float:
        """Upper bound of the share of the catalogue whose genre labels contain `term` (guards against a too-wide genre filter)."""
        if self._genre_labels is None:
            try:
                r = self.client.facet(self.collection, key="genres_norm", limit=3000)
                self._genre_labels = {h.value: h.count for h in r.hits}
            except Exception:  # noqa: BLE001  (an unknown share must not block the turn: treated as 0)
                self._genre_labels = {}
        total = max(self.count(), 1)
        t = norm(term)
        return sum(c for g, c in self._genre_labels.items() if t and t in g) / total
