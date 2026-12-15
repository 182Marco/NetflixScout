"""JSON-ready form of the `posters` step: same content as the terminal (shared view)."""
from __future__ import annotations

from typing import Any

from turn import TraceStep

from ...posters_view import posters_view


def serialize_posters_step(step: TraceStep, language: str | None = None) -> dict[str, Any]:
    return {"kind": step.kind, **posters_view(step, language).model_dump(mode="json")}
