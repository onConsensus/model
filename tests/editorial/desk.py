"""An invented piece with a complete history.

Run `python tests/editorial/desk.py` to rewrite the fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from index.repository import SITE
from oc.core.canonical import digest_bytes, digest_object, pretty

FOLDER = oc_testing.FIXTURES / "editorial"
AS_OF = "2026-05-01T00:00:00Z"

DISCLOSED = """\
---
name: {name}
slug: {slug}
disclosures:
  employer: "Tern Institute"
  holdings:
    - "{holding}"
  grants: []
---
"""
DESK = SITE | {
    "_authors/ada.md": DISCLOSED.format(name="Ada", slug="ada", holding="None"),
    "_authors/ben.md": DISCLOSED.format(name="Ben", slug="ben", holding="KELP (small)"),
    "_data/embargoes.yml": "kelp-reads:\n  embargo_until: 2026-03-01T00:00:00Z\n",
    "_data/article_images.yml": 'tern-returns:\n  src: /images/tern.jpg\n'
    '  caption: "AI-generated editorial illustration of a tern."\n',
}  # fmt: skip

DRAFT = """\
---
title: "Tern Returns"
author: ada
date: 2026-05-02
section: research
tags: [quorum]
---
A <dfn data-term="quorum">quorum</dfn> of terns returned, as
[the original paper](/papers/tern-original/) describes.[^one] Two critics agree in print.[^one]

![Terns on a roof](/images/roof.svg)

[^one]: Ada Example, [paper](https://example.org/tern.pdf).
"""

BRIEF = {"question": "Do terns return?", "scope": "One colony", "written_by": "person-ben"}
ABOUT = digest_object("editorial.brief", BRIEF)


def receipt(name: str) -> str:
    return digest_bytes(f"receipt {name}".encode())


def person(name: str, role: str, slug: str | None = None, **changes: Any) -> dict[str, Any]:
    return {"identity_ref": f"person-{name}", "kind": "human", "controller": None, "role": role,
            "author_slug": slug} | changes  # fmt: skip


def record(stage: str, who: str, subject: str, **changes: Any) -> dict[str, Any]:
    return {
        "stage": stage, "identity_ref": f"person-{who}", "subject_digest": subject,
        "evidence_digest": receipt(stage), "outcome": "accepted", "at": "2026-04-10T00:00:00Z",
        "expires": None,
    } | changes  # fmt: skip


def seen(kind: str, state: str, subject: str, **changes: Any) -> dict[str, Any]:
    return {
        "kind": kind, "state": state, "public": True, "subject_digest": subject,
        "evidence_digest": receipt(kind), "at": "2026-04-20T00:00:00Z", "expires": None,
    } | changes  # fmt: skip


def decision(kind: str, role: str, who: str, subject: str, **changes: Any) -> dict[str, Any]:
    return {
        "receipt_digest": receipt(kind), "subject_digest": subject, "decision_type": kind,
        "role": role, "identity_ref": f"person-{who}", "decided_at": "2026-04-15T00:00:00Z",
        "expires": None,
    } | changes  # fmt: skip


def piece(draft: str = DRAFT, **changes: Any) -> dict[str, Any]:
    """Everything done for exactly this draft."""
    now = digest_bytes(draft.encode())
    return {
        "schema_version": "1.0", "slug": "tern-returns", "brief": BRIEF,
        "people": [
            person("ada", "author", "ada"), person("ben", "editor", "ben"),
            person("cy", "scientific_reviewer"), person("di", "fact_checker"),
            person("helper", "assistant", kind="machine", controller="person-ada"),
        ],
        "contributions": [
            {"identity_ref": "person-ada", "kind": "text", "origin": "human",
             "evidence_digest": None},
            {"identity_ref": "person-helper", "kind": "copy_edit", "origin": "machine",
             "evidence_digest": None},
        ],
        "records": [
            record("dossier", "ada", ABOUT), record("outline", "ada", ABOUT),
            record("draft", "ada", now), record("fact_check", "di", now),
            record("author_decision", "ada", now),
            record("monitoring", "ben", now, expires="2026-10-01T00:00:00Z"),
        ],
        "observations": [
            seen("pull_request", "merged", now), seen("checks", "success", now),
            seen("publication", "published", now),
        ],
        "decisions": [
            decision("scientific_review", "scientific_reviewer", "cy", now),
            decision("editorial_acceptance", "editor", "ben", now),
        ],
        "illustrations": [{"path": "images/roof.svg", "origin": "human"},
                          {"path": "images/tern.jpg", "origin": "machine"}],
        "disclosures": [{"author_slug": slug, "reviewed_at": "2026-02-01T00:00:00Z"}
                        for slug in ("ada", "ben")],
    } | changes  # fmt: skip


def dossier(draft: str = DRAFT, *checks: dict[str, Any]) -> dict[str, Any]:
    """An empty citation dossier with the given checks added as problems."""
    return {
        "schema_version": "1.0", "as_of": AS_OF, "article": digest_bytes(draft.encode()),
        "library": receipt("library"), "policy_revision": receipt("policy"), "citations": [],
        "problems": list(checks),
    }  # fmt: skip


def proposed(draft: str = DRAFT) -> dict[str, Any]:
    """The same piece before anyone reviewed it, with green checks."""
    now = digest_bytes(draft.encode())
    return piece(
        draft, records=piece(draft)["records"][:3], decisions=[],
        observations=[seen("pull_request", "open", now), seen("checks", "success", now)],
    )  # fmt: skip


def files() -> dict[str, bytes]:
    return {
        "citations.json": pretty(dossier()).encode(), "draft.md": DRAFT.encode(),
        "piece.json": pretty(piece()).encode(), "proposed.json": pretty(proposed()).encode(),
    }  # fmt: skip


if __name__ == "__main__":
    oc_testing.write_tree(FOLDER, files())
