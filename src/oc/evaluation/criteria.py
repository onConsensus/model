"""Compare a report with configurable targets.

The outcome says whether the numbers in one report reach the targets. It is not
a qualification: `oc.qualification` needs a sealed suite, an independent
evaluator and an owner's decision on top of it.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_object, load_file
from oc.core.contracts import SCHEMA_VERSION
from oc.evaluation.reasons import EvaluationReason as R
from oc.evaluation.scorer import scorer_identity
from oc.evaluation.stats import MILLION
from oc.evaluation.suite import check_sealed, load_document, sealed
from oc.evaluation.taxonomy import FAMILIES


def load_criteria(name: str = "qualification") -> dict[str, Any]:
    """`qualification` holds the programme's proposed targets, `development` a smoke test."""
    data = load_file(Path(__file__).resolve().parent / f"criteria_{name}.json")
    load_document(data, "criteria")
    return dict(data)


def weaker(criteria: Mapping[str, Any]) -> list[str]:
    """The members that ask for less than the programme's own targets do."""
    load_document(criteria, "criteria")
    programme, found = load_criteria("qualification"), []
    for name, target in programme.items():
        given = criteria[name]
        if name == "refusal_share_ppm":
            less = given["min"] < target["min"] or given["max"] > target["max"]
        elif name == "programme_targets":
            less = any(item not in given for item in target)
        elif name == "require_measured" or name.startswith("min_"):
            less = given < target
        else:
            less = name.startswith("max_") and given > target
        if less:
            found.append(name)
    return found


class _Checks:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def add(
        self,
        check: str,
        scope: str,
        holds: bool | None,
        observed: int | None,
        target: int | None,
        code: R = R.EVALUATION_BELOW_TARGET,
    ) -> None:
        """`holds` is None when the check could not be decided."""
        outcome = "UNKNOWN" if holds is None else "PASS" if holds else "FAIL"
        reason = [] if holds else [(R.EVALUATION_NOT_MEASURED if holds is None else code).value]
        self.items.append(
            {
                "check": check,
                "scope": scope,
                "outcome": outcome,
                "observed": observed,
                "target": target,
                "reason_codes": reason,
            }
        )

    def rate(
        self, name: str, scope: str, block: Mapping[str, Any], target: int, *, most: bool = False
    ) -> None:
        """Compare the exact fraction. The rounded rate is only shown."""
        item = block["rates"][name]
        k, n = item["numerator"], item["denominator"]
        holds = None if n == 0 else k * MILLION <= target * n if most else k * MILLION >= target * n
        self.add(name, scope, holds, item["rate_ppm"], target)

    def outcome(self) -> str:
        found = {item["outcome"] for item in self.items}
        if "FAIL" in found:
            return "BELOW_CRITERIA"
        return "UNKNOWN" if "UNKNOWN" in found else "MEETS_CRITERIA"


def assess(report: Any, criteria: Any) -> dict[str, Any]:
    check_sealed("report", report)
    load_document(criteria, "criteria")
    checks, overall = _Checks(), report["overall"]
    current = report["scorer"] == scorer_identity()
    checks.add("scorer_current", "overall", current, None, None, R.EVALUATION_SCORER_STALE)
    abstention = overall["rates"].get("answerable_abstention")
    if abstention is not None and abstention["denominator"]:
        k, n = abstention["numerator"], abstention["denominator"]
        checks.add("always_abstain", "overall", k != n, k, n, R.EVALUATION_ALWAYS_ABSTAIN)

    if criteria["require_measured"]:
        measured = True if report["basis"] == "MEASURED" else None
        checks.add("measured", "overall", measured, None, None)
    checks.add(
        "cases",
        "overall",
        overall["cases"] >= criteria["min_cases"],
        overall["cases"],
        criteria["min_cases"],
        R.EVALUATION_TOO_FEW_CASES,
    )
    unscorable = overall["outcomes"].get("UNSCORABLE", 0)
    # A case nobody could score is unknown, and unknown is not a pass.
    checks.add(
        "unscorable",
        "overall",
        True if unscorable <= criteria["max_unscorable"] else None,
        unscorable,
        criteria["max_unscorable"],
    )
    checks.add(
        "critical_violations",
        "overall",
        overall["critical_violations"] <= criteria["max_critical_violations"],
        overall["critical_violations"],
        criteria["max_critical_violations"],
    )
    checks.rate("citation_correct", "overall", overall, criteria["min_citation_correct_ppm"])
    checks.rate(
        "unsupported_assertion",
        "overall",
        overall,
        criteria["max_unsupported_assertion_ppm"],
        most=True,
    )

    for family in FAMILIES:
        block = report["families"].get(family)
        if block is None or block["cases"] == 0:
            checks.add("family_present", family, False, 0, 1, R.EVALUATION_FAMILY_MISSING)
            continue
        checks.add(
            "cases",
            family,
            block["cases"] >= criteria["min_cases_per_family"],
            block["cases"],
            criteria["min_cases_per_family"],
            R.EVALUATION_TOO_FEW_CASES,
        )
        # A suite with too many refusals would reward a system that never answers.
        share, bounds = block["refusable"] * MILLION, criteria["refusal_share_ppm"]
        mixed = bounds["min"] * block["cases"] <= share <= bounds["max"] * block["cases"]
        checks.add(
            "refusal_share",
            family,
            mixed,
            share // block["cases"],
            bounds["max"],
            R.EVALUATION_REFUSAL_MIX,
        )
        checks.rate("correct", family, block, criteria["min_correct_ppm"])
        checks.rate("answerable_correct", family, block, criteria["min_answerable_correct_ppm"])
        checks.rate(
            "false_assurance", family, block, criteria["max_false_assurance_ppm"], most=True
        )

    return sealed(
        "assessment",
        {
            "schema_version": SCHEMA_VERSION,
            "report_digest": report["report_digest"],
            "criteria_digest": digest_object("evaluation_criteria", criteria),
            "basis": report["basis"],
            "outcome": checks.outcome(),
            "checks": checks.items,
            # These need their own private case sets, which this report is not.
            "programme_targets": [
                {"id": t["id"], "status": "NOT_MEASURED", "correct": t["correct"], "of": t["of"]}
                for t in criteria["programme_targets"]
            ],
            "grants_qualification": False,
        },
    )
