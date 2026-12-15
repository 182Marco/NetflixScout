"""Channel-neutral view of the `posters` step: which works of the turn have no poster card, and why.

The step exists only when at least one work could not be resolved, so that a missing card is never
silent. Reads only `step.data`; imports nothing but `turn`.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from turn import TraceStep, label_language

LABELS = {
    "it": {
        "title": "LOCANDINE",
        "intro": "Opere senza scheda con locandina",
        "no_imdb_id": "senza ID IMDb",
        "call_limit_reached": "limite di chiamate raggiunto",
        "rate_limited": "limite di richieste TMDb",
        "not_found": "non trovata su TMDb",
        "unverified": "identità non verificata",
        "too_many": "troppe opere citate",
        "error": "errore",
        "skipped": "non cercata",
    },
    "en": {
        "title": "POSTERS",
        "intro": "Works without a poster card",
        "no_imdb_id": "no IMDb id",
        "call_limit_reached": "call limit reached",
        "rate_limited": "TMDb rate limit",
        "not_found": "not found on TMDb",
        "unverified": "identity not verified",
        "too_many": "too many works cited",
        "error": "error",
        "skipped": "not searched",
    },
    "de": {
        "title": "POSTER",
        "intro": "Werke ohne Posterkarte",
        "no_imdb_id": "keine IMDb-ID",
        "call_limit_reached": "Aufruflimit erreicht",
        "rate_limited": "TMDb-Ratenlimit",
        "not_found": "auf TMDb nicht gefunden",
        "unverified": "Identität nicht bestätigt",
        "too_many": "zu viele genannte Werke",
        "error": "Fehler",
        "skipped": "nicht gesucht",
    },
}


class PosterRow(BaseModel):
    title: str
    year: int | None = None
    reason: str

    def text(self) -> str:
        return f"{self.title} ({self.year}): {self.reason}" if self.year else f"{self.title}: {self.reason}"


class PostersView(BaseModel):
    title: str
    intro: str
    items: list[PosterRow] = Field(default_factory=list)


def posters_view(step: TraceStep, language: str | None = None) -> PostersView:
    labels = LABELS[label_language(language)]
    rows = []
    for raw in step.data.get("items") or []:
        if not isinstance(raw, dict) or not isinstance(raw.get("title"), str):
            continue
        key = str(raw.get("reason") or raw.get("status") or "error")
        year = raw.get("year")
        rows.append(PosterRow(title=raw["title"], year=year if isinstance(year, int) else None, reason=labels.get(key, labels["skipped"] if key == "skipped" else key)))
    return PostersView(title=labels["title"], intro=labels["intro"], items=rows)
