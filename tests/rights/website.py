"""A proposed reading of the website's licence split, for tests.

The paths and terms follow LICENSE, LICENSE-DATA and `_data/embargoes.yml` at
the pinned commit. The reading is a machine's proposal: without a receipt from
the owner, every permission in it evaluates to UNKNOWN. The receipts used in
tests are invented and confirm nothing about the real website.

Run `python tests/rights/website.py` to rewrite the committed fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import digest_bytes, pretty
from oc.core.interfaces import Action
from oc.rights.policy import instrument_subject
from review.ledgers import Ledger

REPOSITORY = "onConsensus/website"
REVISION = "git:407419843836b239379ecd340e358ed49fcc5aee"
ISSUED = "2026-01-10T00:00:00Z"
AS_OF = "2026-01-15T12:00:00Z"
VALID_UNTIL = "2027-01-01T00:00:00Z"
OWNER = "On Consensus and contributors"
LEGACY = "methodology/folding-schemes-without-romance/**"

_LOCAL = ("acquire", "store", "index", "retrieve_local")


def instrument(name: str, title: str, holder: str | None, clause: str, **terms: Any) -> Any:
    return {
        "instrument_id": name,
        "title": title,
        "holder": holder,
        "clause": clause,
        "permits": terms.get("permits", {}),
        "obligations": terms.get("obligations", []),
    } | ({"authority_ref": "fixture-owner"} if holder == OWNER else {})


def allow(*actions: str) -> dict[str, str]:
    return dict.fromkeys(actions, "ALLOW")


# `train` is stated nowhere, and `embed` and `transfer_hosted` only where the
# terms carry no condition. Those questions belong to the owner.
INSTRUMENTS = [
    instrument(
        "cc-by-sa-4.0",
        "Editorial content",
        OWNER,
        "LICENSE item 1; LICENSE-CONTENT",
        permits=allow(*_LOCAL, "commercial_reuse", "redistribute"),
        obligations=["ATTRIBUTION", "INDICATE_CHANGES", "SHARE_ALIKE"],
    ),
    instrument(
        "mit",
        "Code, configuration and stylesheets",
        OWNER,
        "LICENSE item 2; LICENSE-CODE",
        permits=allow(*_LOCAL, "embed", "transfer_hosted", "commercial_reuse", "redistribute"),
        obligations=["INCLUDE_NOTICE"],
    ),
    instrument(
        "cc0-1.0",
        "Generated evidence data",
        OWNER,
        "LICENSE item 3; LICENSE-DATA",
        permits=allow(*_LOCAL, "embed", "transfer_hosted", "commercial_reuse", "redistribute"),
    ),
    instrument(
        "marks",
        "Name, masthead and logo",
        OWNER,
        "LICENSE, reserved marks",
        permits=allow(*_LOCAL)
        | {"commercial_reuse": "DENY", "redistribute": "DENY", "train": "DENY"},
    ),
    instrument("third-party", "Third-party terms", None, "_third_party/licenses.json"),
    instrument("dataset-terms", "Input dataset terms", None, "the study's DATA-SOURCE.md"),
    instrument("legacy", "Withdrawn legacy record", None, "LICENSE-DATA, exclusions"),
]


def rule(name: str, paths: list[str], *instruments: str, **terms: Any) -> dict[str, Any]:
    return {
        "rule_id": name,
        "paths": paths,
        "except": terms.get("exceptions", []),
        "instruments": list(instruments),
        "copy_depth": terms.get("copy_depth"),
    }


_SEPARATE = ["_third_party/**", "methodology/evidence/**", LEGACY]
_MARKS = ["images/logo.svg", "favicon.ico"]

RULES = [
    rule(
        "generated-evidence",
        [
            "methodology/*/result.json",
            "methodology/evidence/*/receipt.json",
            "methodology/evidence/*/manifest.json",
            "methodology/evidence/*/results/**",
            "methodology/evidence/*/pilot/**",
            "methodology/exploratory/**/*.json",
            "methodology/exploratory/**/*.jsonl",
            "methodology/exploratory/**/*.log",
            "methodology/exploratory/**/*.zip",
            "methodology/run-*.json",
            "methodology/editions/**/provenance/**",
            ".github/research-desk/rehearsals/**/provenance/**",
        ],
        "cc0-1.0",
        exceptions=[LEGACY],
    ),
    rule("evidence-inputs", ["methodology/evidence/*/inputs/**"], copy_depth=4),
    rule("third-party", ["_third_party/**"], "third-party"),
    rule("datasets", ["methodology/experiment-*/*.csv"], "dataset-terms"),
    rule("legacy", [LEGACY], "legacy"),
    rule("marks", _MARKS, "marks"),
    rule(
        "prose",
        ["**/*.md", "images/**"],
        "cc-by-sa-4.0",
        exceptions=[*_SEPARATE, *_MARKS],
    ),
    # LICENSE splits these by part, or names two licences without saying which.
    # Until someone maps the parts, a use has to be allowed by both.
    rule(
        "mixed",
        [
            "**/*.html",
            "_data/**",
            "methodology/experiment-*/protocol/**",
            "methodology/experiment-*/claims.json",
            "methodology/editions/**/edition.json",
            "methodology/schemas/**",
        ],
        "cc-by-sa-4.0",
        "mit",
        exceptions=[*_SEPARATE, "**/*.md"],
    ),
    rule(
        "code",
        ["**/*.scss", "**/*.js", "**/*.rb", "**/*.yml", "**/*.py", "**/*.sh"],
        "mit",
        exceptions=[*_SEPARATE, "_data/**", "methodology/experiment-*/protocol/**"],
    ),
]


def policy() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "project": "onconsensus",
        "issued_at": ISSUED,
        "valid_until": VALID_UNTIL,
        "audiences": [
            {"audience": "operator", "max_sensitivity": "public"},
            {"audience": "editor", "max_sensitivity": "restricted"},
        ],
        "instruments": INSTRUMENTS,
        "scopes": [
            {
                "repository": REPOSITORY,
                "revisions": [REVISION],
                "min_sensitivity": "public",
                "rules": RULES,
                "spans": [],
            }
        ],
        "grants": [],
        "embargoes": [
            {
                "embargo_id": "coordination-disclosure-window",
                "repository": REPOSITORY,
                "paths": ["_posts/2026-04-30-coordination-disclosure-window.md"],
                "digests": [
                    "sha256:456c39124d9c779b07a8d55d29fac82c2fbc6f7d63f8bc5c85b9f47ec0676f80"
                ],
                "until": "2026-12-15T14:00:00Z",
                "digest_scope": "whole_source",
                "authority_ref": "fixture-owner",
            }
        ],
        "withdrawals": [],
    }


def confirmations(document: dict[str, Any], at: str = "2026-01-05T00:00:00Z") -> Ledger:
    """An invented ledger in which an invented owner confirms every reading."""
    ledger = Ledger().person("fixture-owner", "release_owner")
    for index, item in enumerate(document["instruments"]):
        ledger.decide(
            "fixture-owner",
            "rights_interpretation",
            at,
            receipt_id=f"interpretation-{index}",
            subject_digest=instrument_subject(item),
        )
    return ledger


def source(path: str, **changes: Any) -> dict[str, Any]:
    return {
        "source_id": "subject",
        "project": "onconsensus",
        "kind": "repository_file",
        "repository": REPOSITORY,
        "revision": REVISION,
        "path": path,
        "digest": digest_bytes(b"synthetic bytes for " + path.encode()),
        "sensitivity": "public",
    } | changes


def query(path: str, action: Action) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "source": source(path),
        "span": None,
        "action": action.value,
        "audience": "operator",
        "as_of": AS_OF,
    }


def committed() -> dict[str, dict[str, bytes]]:
    document = policy()
    post = "_posts/2026-04-30-coordination-disclosure-window.md"
    result = "methodology/experiment-raft-prevote/result.json"
    files = {
        "policy.json": document,
        "reviews.json": confirmations(document).document,
        "allowed.json": query(result, Action.REDISTRIBUTE),
        "training.json": query(result, Action.TRAIN),
        "embargoed.json": query(post, Action.RETRIEVE_LOCAL),
    }
    return {"website": {name: pretty(value).encode() for name, value in files.items()}}


if __name__ == "__main__":
    for bundle, files in committed().items():
        oc_testing.write_tree(oc_testing.FIXTURES / "rights" / bundle, files)
