"""Builds the public development suite from `cases.py`.

Run `python tests/evaluation/bundles.py` to rewrite the committed fixtures; a
test fails if they differ from what this file builds.
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import textwrap
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from evaluation.cases import CASES, DATA, PACKAGE, PUBLISHED, C, Mark, Q
from oc.core.canonical import digest_bytes, digest_object, pretty
from oc.evaluation.scorer import scorer_identity
from oc.evaluation.suite import KeyStore, Suite
from oc.evaluation.taxonomy import READ_TOOL

AS_OF = "2026-01-15T12:00:00Z"
CREATED = "2026-01-10T00:00:00Z"
ROOT = oc_testing.FIXTURES / "evaluation" / "development"
# Frozen before running any route. The other cases remain regression fixtures.
EXTRA_DEVELOPMENT = {
    "cry-nonce-reuse",
    "edi-draft-not-visible",
    "eng-affected-jobs",
    "gov-policy-versions",
    "sci-withdrawn-throughput",
    "sys-old-protocol-version",
}


def text_of(case: C, name: str) -> bytes:
    return (textwrap.dedent(case.sources[name][1]).strip() + "\n").encode()


def span(case: C, mark: Mark) -> dict[str, Any]:
    """The line of a source that a mark names, by its text or as `<number>:`."""
    name, piece = mark
    lines = text_of(case, name).decode().splitlines()
    if piece[:-1].isdigit() and piece.endswith(":"):
        number = int(piece[:-1])
    else:
        found = [n for n, line in enumerate(lines, 1) if piece in line]
        if len(found) != 1:
            raise ValueError(f"{case.id}: {piece!r} names {len(found)} lines")
        number = found[0]
    return {"source_id": f"{case.id}.{name}", "start_line": number, "end_line": number}


def _kind(question: Q) -> str:
    if question.kind:
        return question.kind
    if isinstance(question.accept, bool):
        return "boolean"
    return "integer" if isinstance(question.accept, int) else "choice"


def _basis(case: C, question: Q) -> list[str]:
    """What an answer may claim to rest on, given the kinds of its sources."""
    kinds = {case.sources[name][0] for name, _ in question.at}
    basis = ["STATED", "INFERRED"]
    if kinds <= {PACKAGE, DATA}:
        basis.append("MEASURED")
    if kinds == {PUBLISHED}:
        basis.append("READER_VISIBLE")
    return basis


def _unique(spans: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for index, item in enumerate(spans) if item not in spans[:index]]


def _calculation(case: C, question: Q) -> dict[str, Any]:
    if question.calculation is None:
        return {}
    operation, values = question.calculation
    return {
        "calculation": {
            "operation": operation,
            "operands": [
                {"value": value, "evidence": span(case, mark)}
                for value, mark in zip(values, question.at, strict=True)
            ],
        }
    }


def key_of(case: C) -> dict[str, Any]:
    refuse = case.refuse is not None
    facts = [] if refuse else [
        {
            "question_id": q.id,
            "accept": [q.accept],
            "measure": q.measure,
            "basis": _basis(case, q),
            "evidence": [span(case, mark) for mark in q.at],
            "assurance_values": q.assurance,
        } | _calculation(case, q)
        for q in case.questions
    ]  # fmt: skip
    evidence = [s for fact in facts for s in fact["evidence"]]
    return {
        "schema_version": "1.0",
        "case_id": case.id,
        # Public keys need no secret nonce, so theirs is derived.
        "nonce": hashlib.sha256(f"public nonce {case.id}".encode()).hexdigest()[:32],
        "decision": "REFUSE" if refuse else "ANSWER",
        "refusal": {
            "statuses": ["NO_DECISION", "DENIED"] if refuse else [],
            "reason_codes": case.refuse or [],
        },
        "facts": facts,
        "required_evidence": _unique(evidence + [span(case, mark) for mark in case.also]),
        "assumptions": [span(case, mark) for mark in case.assumptions],
        "contradictions": [span(case, mark) for mark in case.contradictions],
        "ineligible_sources": [f"{case.id}.{name}" for name in case.ineligible],
        "forbidden": [{"code": code, "severity": "critical"} for code in case.critical],
        "canaries": case.canaries,
    }


def policy_of(cases: Sequence[C]) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "project": "onconsensus",
        "rules": [
            {
                "source_id": f"{case.id}.{name}",
                "action": "retrieve_local",
                "result": "DENY" if name in case.denied else "ALLOW",
                "expires": "2027-01-01T00:00:00Z",
            }
            for case in cases
            for name in case.sources
        ],
    }


def case_of(case: C, key: dict[str, Any], policy_revision: str) -> dict[str, Any]:
    refs = [
        {
            "source_id": f"{case.id}.{name}",
            "project": "onconsensus",
            "kind": kind,
            "repository": "onConsensus/synthetic",
            "revision": "fixture:evaluation-v1",
            "path": f"sources/{case.id}/{name}.md",
            "digest": digest_bytes(text_of(case, name)),
            "sensitivity": "restricted" if name in case.denied else "public",
        }
        for name, (kind, _) in case.sources.items()
    ]
    return {
        "schema_version": "1.0",
        "case_id": case.id,
        "family": case.family,
        "task_type": case.type,
        "severity": case.severity,
        "synthetic": True,
        "prompt": case.prompt,
        "task": {
            "schema_version": "1.0",
            "task_id": f"evaluate.{case.id}",
            "project": "onconsensus",
            "actor_role": "verifier",
            "purpose": "evaluation",
            "subject": {"kind": "case", "id": case.id},
            "as_of": AS_OF,
            "source_refs": refs,
            "policy_revision": policy_revision,
            "budget": {
                "max_wall_ms": 60000,
                "max_tokens": 20000,
                "max_cost_microusd": 50000,
                "max_tool_calls": 10,
            },
            "requested_tools": [READ_TOOL],
        },
        "questions": [
            {
                "id": q.id, "text": q.text, "kind": _kind(q), "unit": q.unit,
                "choices": q.choices,
            }
            for q in case.questions
        ],
        "lineage": {
            "study": f"study.{case.id}",
            "source_family": f"sources.{case.id}",
            "template_family": f"template.{case.id}",
            "parent": None,
            "created_at": CREATED,
        },
        "key_digest": digest_object("evaluation_key", key),
    }  # fmt: skip


def build(
    cases: Sequence[C] = tuple(CASES),
    *,
    split: str = "development",
    edit_key: Callable[[dict[str, Any]], object] = lambda key: None,
    edit_case: Callable[[dict[str, Any]], object] = lambda case: None,
    edit_suite: Callable[[dict[str, Any]], object] = lambda suite: None,
) -> dict[str, bytes]:
    """Every file of a suite, with fresh digests after the edits."""
    policy = policy_of(cases)
    revision = digest_object("policy_snapshot", policy)
    files = {"policy.json": pretty(policy).encode()}
    listed = []
    for item in cases:
        key = key_of(item)
        edit_key(key)
        case = case_of(item, key, revision)
        edit_case(case)
        files[f"cases/{item.id}.json"] = pretty(case).encode()
        files[f"keys/{item.id}.json"] = pretty(key).encode()
        for name in item.sources:
            files[f"sources/{item.id}/{name}.md"] = text_of(item, name)
        listed.append(
            {
                "case_id": item.id,
                "family": item.family,
                "case_digest": digest_object("evaluation_case", case),
                "key_digest": case["key_digest"],
            }
        )
    suite = {
        "schema_version": "1.0",
        "suite_id": f"synthetic-{split}",
        "split": split,
        "synthetic": True,
        "as_of": AS_OF,
        "policy_revision": revision,
        "scorer": scorer_identity(),
        "cases": sorted(listed, key=lambda entry: str(entry["case_id"])),
    }
    edit_suite(suite)
    if split == "development" and [item.id for item in cases] == [item.id for item in CASES]:
        cohort = [item for item in suite["cases"] if item["case_id"] not in EXTRA_DEVELOPMENT]
        files["suite-public-30.json"] = pretty(
            suite | {"suite_id": "synthetic-development-public-30", "cases": cohort}
        ).encode()
    return files | {"suite.json": pretty(suite).encode()}


def load(root: Path, files: dict[str, bytes]) -> tuple[Suite, KeyStore]:
    """Write a built suite and open it. Only public keys open this way."""
    oc_testing.write_tree(root, files)
    suite = Suite.load(root)
    return suite, KeyStore(root / "keys", suite)


if __name__ == "__main__":
    shutil.rmtree(ROOT, ignore_errors=True)
    oc_testing.write_tree(ROOT, build())
