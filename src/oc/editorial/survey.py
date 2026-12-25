"""Count open questions over a whole snapshot. Unpublished pieces are not named."""

from __future__ import annotations

from collections import Counter
from typing import Any

from oc.core.schema import validate
from oc.editorial.checks import Draft, authorship, embargo, images, interests
from oc.editorial.piece import Piece
from oc.editorial.suggest import glossary
from oc.index.site import SiteIndex


def survey(index: SiteIndex, as_of: str) -> dict[str, Any]:
    """A `v1/editorial/survey` document. Nothing is recorded yet, so much is unknown."""
    counts: dict[str, Counter[str]] = {"visible": Counter(), "held": Counter()}
    sizes: Counter[str] = Counter()
    places = []
    for page in index.collection("posts"):
        group = "visible" if page.visible(as_of) else "held"
        sizes[group] += 1
        empty: dict[str, Any] = {
            "schema_version": "1.0", "slug": page.slug, "brief": None, "people": [],
            "contributions": [], "records": [], "observations": [], "decisions": [],
            "illustrations": [], "disclosures": [],
        }  # fmt: skip
        draft, piece = Draft(index.read(page.path), page.path, index), Piece(empty, as_of)
        found = [*authorship(draft, piece), *interests(draft, piece), *images(draft, piece),
                 *embargo(draft, piece)]  # fmt: skip
        counts[group].update({p.code.value for p in found})
        if group == "visible":
            places += [{"code": p.code.value, "where": p.where} for p in found
                       if p.outcome == "FAIL"]  # fmt: skip
    result = {
        "schema_version": "1.0", "revision": index.revision, "as_of": as_of,
        "pieces": dict(sizes), "pieces_with": {g: dict(c) for g, c in counts.items()},
        "against_the_standards": places, "glossary": glossary((), index),
    }  # fmt: skip
    validate(result, "v1/editorial/survey.schema.json")
    return result
