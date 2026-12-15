"""Render the `posters` step: the works that got no poster card, with the reason."""
from __future__ import annotations

from turn import TraceStep

from ...posters_view import posters_view
from ..box import print_box


def render_posters(step: TraceStep, language: str | None = None) -> None:
    view = posters_view(step, language)
    print_box("🖼️", view.title)
    print(f"  {view.intro}:")
    for row in view.items:
        print(f"    - {row.text()}")
