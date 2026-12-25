"""The website's registered protocols, read as they are.

A registered protocol is never edited, so this module only projects it. Much of
a protocol is prose. Prose members are listed for a person to read: guessing
their meaning would turn a reader into an author.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.design.cases import planned_cases
from oc.design.reasons import DesignReason as R
from oc.manifest.findings import Findings
from oc.manifest.records import parse_object, sha256_ref, text_or_none

_KINDS = {"exhaustive_grid": "exhaustive", "fixed_cases": "fixed", "sample": "sample"}
_CLASSES = {"independent_replication": "replication"}
_PROSE = ("stopping_rule", "multiplicity", "missingness", "exclusions", "unit", "seed_derivation")


def _product(grid: Mapping[str, Any] | None) -> int | None:
    if grid is None:
        return None
    return math.prod(
        len(range(level["from"], level["to"] + 1, level["step"]))
        if isinstance(level, dict)
        else len(level)
        for level in grid.values()
    )


def read_protocol(data: bytes, path: str) -> dict[str, Any]:
    """Project one protocol file. The view carries the digest of its exact bytes."""
    document = parse_object(data, path)
    findings = Findings()
    try:
        inclusion, precision = document["inclusion"], document["precision"]
        cases = {
            "kind": _KINDS[inclusion["kind"]],
            "planned_cases": inclusion["planned_cases"],
            "listed": len(inclusion["cases"]) if "cases" in inclusion else None,
            "grid_product": _product(inclusion["grid"]),
        }
        if document["status"] != "registered":
            findings.fail("registration", R.DESIGN_UNREGISTERED, path)
        supersedes = document["supersedes"]
        if (document["version"] > 1) != (supersedes is not None):
            findings.fail("supersedes", R.DESIGN_PREDECESSOR_MISMATCH, path)
        kinds = Counter(control["kind"] for control in document["controls"])
        exact = precision["kind"] == "exact"
        if exact == (cases["kind"] == "sample"):
            findings.fail("uncertainty", R.DESIGN_UNCERTAINTY_MISMATCH, precision["kind"])
        settled = cases["listed"] if cases["listed"] is not None else cases["grid_product"]
        if settled != cases["planned_cases"]:
            # The rule that excludes or adds combinations is written in prose.
            findings.unknown("cases", R.DESIGN_PROSE_ONLY, "inclusion.case_id")
        for name in _PROSE:
            if document[name]:
                findings.unknown("prose", R.DESIGN_PROSE_ONLY, name, required=False)
        replicates = document["replicates"]
        cls = _CLASSES.get(document["class"], document["class"])
        if cls == "replication" and replicates is None:
            findings.fail("replication", R.DESIGN_REPLICATION_TARGET_MISSING, path)
        for check in ("registration", "supersedes", "uncertainty", "cases"):
            findings.settle(check)
        view = {
            "schema_version": "1.0",
            "path": path,
            "digest": digest_bytes(data),
            "study": document["study"],
            "version": document["version"],
            "class": cls,
            "data_exposure": text_or_none(document.get("data_exposure")),
            "supersedes": {
                "version": supersedes["version"],
                "digest": sha256_ref(supersedes["sha256"], path),
                "changes": supersedes["changes"],
            }
            if supersedes
            else None,
            "replicates": sha256_ref(replicates["edition_digest"], path) if replicates else None,
            "cases": cases,
            "uncertainty": {
                # Whether an interval covers sampling or simulation error is prose.
                "source": "none" if exact else "unstated",
                "confidence": text_or_none(precision.get("confidence")),
                "target_half_width": text_or_none(precision.get("target_half_width")),
                "smallest_effect": text_or_none(precision.get("minimum_meaningful_difference")),
            },
            "controls": {kind: kinds[kind] for kind in ("positive", "negative", "oracle")},
            "prose_only": [name for name in _PROSE if document[name]],
            "findings": findings.to_list(),
            "verdict": findings.verdict.value,
        }
    except (KeyError, TypeError, AttributeError, ValueError):
        raise OcError(R.DESIGN_PROTOCOL_INVALID, "not a registered protocol", where=path) from None
    validate(view, "v1/design/protocol_view.schema.json")
    return view


def protocol_ledger(
    data: bytes, path: str, grids: Sequence[Mapping[str, Any]] = ()
) -> dict[str, Any]:
    """The planned cases of a registered protocol.

    `grids` restate a prose rule in structured form. They are the reader's
    interpretation, so a wrong one is refused unless it gives the planned count.
    """
    view, document = read_protocol(data, path), parse_object(data, path)
    control = {"negative_control": False}
    listed = [
        {
            "case_id": case["case_id"],
            "pair_id": case.get("pair_id"),
            "split": "evaluation",
            "params": {},
        }
        | control
        for case in document["inclusion"].get("cases", [])
    ]
    cases = planned_cases(grids, [] if grids else listed, view["cases"]["planned_cases"])
    body = {
        "schema_version": "1.0",
        "study": view["study"],
        "plan_version": view["version"],
        "plan_digest": view["digest"],
        "count": len(cases),
        "splits": dict(Counter(case["split"] for case in cases)),
        "negative_controls": sum(case["negative_control"] for case in cases),
        "cases": cases,
    }
    ledger = body | {"ledger_digest": digest_object("design.case_ledger", body)}
    validate(ledger, "v1/design/case_ledger.schema.json")
    return ledger


def compare_protocols(before: Mapping[str, Any], after: Mapping[str, Any]) -> Findings:
    """Whether the later view correctly supersedes the earlier one."""
    findings = Findings()
    if before["study"] != after["study"]:
        findings.fail("study", R.DESIGN_STUDY_MISMATCH, after["study"])
    if before["digest"] == after["digest"]:
        findings.ok("unchanged")
        return findings
    if after["version"] != before["version"] + 1:
        findings.fail("version", R.DESIGN_VERSION_NOT_INCREASED, str(after["version"]))
    declared = after["supersedes"]
    if declared is None or (declared["version"], declared["digest"]) != (
        before["version"],
        before["digest"],
    ):
        findings.fail("supersedes", R.DESIGN_PREDECESSOR_MISMATCH, after["path"])
    for check in ("study", "version", "supersedes"):
        findings.settle(check)
    return findings
