"""Descriptions of the schema-5 additions (the TMDb original language). Kept apart from `schema_notes.py` (the runtime v2 schema) and from
`schema_notes_v3.py`, and added in memory only while a schema-5 generator runs (`applied`), exactly like the v3 and MovieLens notes.
"""
from __future__ import annotations

from contextlib import contextmanager

TABLES_OL = {
    "work_original_language": (
        "TMDb's `original_language` of a film or series: one code per TMDb id tried (`basis` says where the id came from). Kept beside `work_language`, which lists every language "
        "the catalogue links to a work, spoken ones included, and is NOT the original language. A work without rows has no TMDb id in the catalogue: "
        "that says nothing about its language."
    ),
}

GROUP_OL = {"work_original_language": "work"}

COLUMNS_OL = {
    "work_original_language.work_id": "The work the answer belongs to.",
    "work_original_language.basis": (
        "Which identifier of the work led to this answer: `db_column` (the work's own TMDb id), `db_external` (the TMDb id in the external-id table, "
        "when it differs) or `movielens` (the TMDb id MovieLens gives for the same IMDb title)."
    ),
    "work_original_language.endpoint": "TMDb section asked: `movie` for films and their short and TV-film variants, `tv` for series.",
    "work_original_language.tmdb_id": "The TMDb id that was asked.",
    "work_original_language.status": "`known`: TMDb gave a language code. `tmdb_not_found`: TMDb answered 404 for that id (the id is not a title on TMDb).",
    "work_original_language.iso639_1": (
        "The code TMDb gives, as it gives it (two lowercase letters). Not every code is an ISO 639-1 language: `cn` and `xx` are kept raw, and "
        "they have no English name in `language`. Empty when `status` is `tmdb_not_found`."
    ),
    "work_original_language.source_id": "The source row that describes TMDb (`tmdb-original-language`).",
    "work_original_language.retrieved_at": "When TMDb was asked (UTC, ISO 8601).",
}

VIEWS_OL = {
    "v_work_original_language": (
        "The original language of each work as TMDb states it: one row per identifier tried. When two identifiers of a work answer with different "
        "languages, both rows are shown and `sources_disagree` is 1: nothing is chosen. `tmdb_not_found` rows have no language."
    ),
}

VIEW_COLUMNS_OL = {
    "v_work_original_language": {
        "work_id": ("integer", "The work."),
        "work_title": ("text", "Primary title of the work."),
        "work_year": ("integer", "Release year (first air year for series)."),
        "work_kind": ("text", "film, short, tv_film, series, miniseries, ..."),
        "basis": ("text", "db_column, db_external or movielens: the identifier that led to this answer."),
        "endpoint": ("text", "movie (films) or tv (series)."),
        "tmdb_id": ("integer", "The TMDb id asked."),
        "status": ("text", "known (a code was given) or tmdb_not_found (TMDb has no such id)."),
        "iso639_1": ("text", "The code as TMDb gives it; empty when not known."),
        "language": ("text", "English name of the language when the code is an ISO 639-1 language in the catalogue; empty otherwise."),
        "sources_disagree": ("integer", "1 when two identifiers of this work give different known codes (both rows are shown)."),
    },
}


@contextmanager
def applied(N):
    """Add the schema-5 descriptions to the notes module `N` for the duration of a block, then restore it."""
    names = ("TABLES", "TABLE_GROUP", "COLUMNS", "VIEWS", "VIEW_COLUMNS")
    saved = {n: dict(getattr(N, n)) for n in names}
    try:
        N.TABLES.update(TABLES_OL)
        N.TABLE_GROUP.update(GROUP_OL)
        N.COLUMNS.update(COLUMNS_OL)
        N.VIEWS.update(VIEWS_OL)
        N.VIEW_COLUMNS.update(VIEW_COLUMNS_OL)
        yield N
    finally:
        for n, d in saved.items():
            getattr(N, n).clear()
            getattr(N, n).update(d)
