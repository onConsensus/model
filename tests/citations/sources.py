"""An invented article and the invented sources it cites.

Run `python tests/citations/sources.py` to rewrite the fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from bibliography.responses import AS_OF, CONFERENCE, HELD, PDF, SEEN, captures, held, tree
from oc.core.canonical import digest_bytes, pretty

FOLDER = oc_testing.FIXTURES / "citations"
CONF = "doi:" + CONFERENCE.lower()
V1, V2 = "arxiv:9912.00001v1", "arxiv:9912.00001v2"
HELD_V2 = held("tide-preprint-2", b"synthetic preprint 2")

ARTICLE = """\
---
title: "An invented article"
---

The authors write that “the leader never waits for a lock.”[^tide] Their proof
needs an honest majority.[^proof]

In four trials the median fell to 41 ms.[^table] Preprints change, and the
second revision says “we now assume synchrony” instead.[^second]

```text
“code is not a quotation”[^nothing]
```

[^tide]: Ada Quill and Bo Rånd, [Tidewheel: View Changes Without Locks](https://doi.org/10.5555/TIDE.2025.7), *Invented Symposium*, 2025, Section 3.1.
[^proof]: Ada Quill and Bo Rånd, [Tidewheel: View Changes Without Locks](https://library.example/tide/7.pdf), 2025, Theorem 2, p. 3.
[^table]: Quill et al., [Tidewheel: View Changes Without Locks](https://doi.org/10.5555/tide.2025.7), 2025, Table 1.
[^second]: Ada Quill and Bo Rånd, [Tidewheel: View Changes Without Locks](https://arxiv.org/abs/9912.00001v2), 2025, p. 2.
"""  # noqa: E501


def part(kind: str, name: str, text: str, heading: str | None = None) -> dict[str, Any]:
    return {"place": {"kind": kind, "first": name, "last": name}, "heading": heading, "text": text}


def text(version: str = CONF, digest: str = HELD["digest"], **changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0", "version": version, "digest": digest, "method": "text_layer",
        "complete": ["page", "section", "theorem", "table"],
        "parts": [
            part("page", "1", "We study view changes."),
            part("page", "2", "In Tidewheel the leader never waits for a\nlock. It does not fol-\n"
                 "low that recovery is fast."),
            part("page", "3", "Theorem 2. Agreement holds if a majority is honest."),
            part("section", "1", "We study view changes.", "Introduction"),
            part("section", "3.1", "In Tidewheel the leader never waits for a\nlock. It does not "
                 "fol-\nlow that recovery is fast.", "The common case"),
            part("theorem", "2", "Agreement holds if a majority is honest."),
            part("table", "1", "servers 4 median 41 ms worst 77 ms"),
            part("table", "2", "servers 100 median 1,250 ms worst 2,900 ms"),
        ],
    } | changes  # fmt: skip


SECOND = text(V2, HELD_V2["digest"], complete=["page"], parts=[
    part("page", "1", "We study view changes."),
    part("page", "2", "Unlike the first version, we now assume synchrony."),
])  # fmt: skip
NOTE = "The common case avoids blocking."
NOTES = {"schema_version": "1.0", "notes": [{
    "note_id": "reading", "version": CONF, "kind": "result", "text": NOTE, "basis": "INFERRED",
    "origin": "machine", "author": "fixture-model", "digest": HELD["digest"], "targets": [],
    "places": [{"kind": "section", "first": "3.1", "last": "3.1"}],
}]}  # fmt: skip


def rule(source: str, action: str) -> dict[str, str]:
    return {"source_id": source, "action": action, "result": "ALLOW",
            "expires": "2027-01-01T00:00:00Z"}  # fmt: skip


def policy(*extra: dict[str, str]) -> dict[str, Any]:
    rules = [rule(h["source_id"], "retrieve_local") for h in (HELD, HELD_V2)]
    return {"schema_version": "1.0", "project": "onconsensus", "rules": [*rules, *extra]}


def files() -> dict[str, bytes]:
    names = {"crossref-conference.json", "crossref-other.json", "arxiv-1.xml", "arxiv-2.xml"}
    holdings = [
        {"version": CONF, "url": PDF, "retrieved_at": SEEN, "source": HELD},
        {"version": V2, "url": "https://arxiv.org/pdf/9912.00001v2", "retrieved_at": SEEN,
         "source": HELD_V2},
    ]  # fmt: skip
    responses = tree(captures(sorted(names), holdings=holdings))
    return {name: data for name, data in responses.items() if name in names | {"captures.json"}} | {
        "article.md": ARTICLE.encode(),
        "notes.json": pretty(NOTES).encode(),
        "texts.json": pretty({"schema_version": "1.0", "texts": [text(), SECOND]}).encode(),
        "policy.json": pretty(policy(rule(HELD["source_id"], "redistribute"))).encode(),
    }


assert digest_bytes(b"synthetic conference paper") == HELD["digest"]
__all__ = ["AS_OF"]

if __name__ == "__main__":
    oc_testing.write_tree(FOLDER, files())
