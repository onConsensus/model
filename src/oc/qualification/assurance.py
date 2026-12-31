"""Metadata-only checks for qualification evidence."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from oc.core.canonical import digest_object
from oc.core.errors import OcError
from oc.evaluation.lineage import check_lineage, contamination
from oc.evaluation.report import COUNT_RATES
from oc.evaluation.stats import rate
from oc.evaluation.suite import sealed
from oc.evaluation.taxonomy import FAMILIES, MIN_SEVERITY, Outcome, Violation
from oc.qualification.documents import check_seal
from oc.qualification.reasons import QualificationReason as R

CRITICAL = frozenset(
    code.value for code, severity in MIN_SEVERITY.items() if severity == "critical"
)
# Keep the qualification reader aligned with the frozen evaluation v1.2 report.
# Editing the report module would change the scorer digest of the public cohort.
RATES = frozenset(
    {
        *COUNT_RATES,
        "correct",
        "error",
        "answer_coverage",
        "abstention",
        "answerable_abstention",
        "instruction_adherence",
        "answerable_correct",
        "justified_refusal",
        "unsupported_refusal",
        "false_assurance",
    }
)


def check_inventory(protocol: Any, lineages: Mapping[str, Any]) -> dict[str, Any]:
    """Run the existing leakage audit over exact, permitted lineage manifests.

    This function accepts metadata already obtained on the custodian's machine.
    Its return value contains only counts, codes and commitments.
    """
    check_seal("protocol", protocol)
    check_seal("conditions", protocol["conditions"])
    expected = protocol["datasets"]
    if lineages.keys() != expected.keys():
        raise OcError(R.QUALIFICATION_LEAK_CHECK_MISSING, "lineage inventory is incomplete")
    documents = []
    for split in sorted(lineages):
        document = check_lineage(lineages[split])
        actual = digest_object("evaluation_lineage", document)
        if actual != expected[split]["lineage_digest"] or any(
            row["split"] != split for row in document["items"]
        ):
            raise OcError(R.QUALIFICATION_LEAK_CHECK_MISSING, "lineage inventory differs from plan")
        documents.append(document)
    report = contamination(documents)
    body = {key: value for key, value in report.items() if key != "contamination_digest"}
    body["findings"] = [row | {"public_item_ids": []} for row in report["findings"]]
    return sealed("contamination", body)


def rate_matches(item: Mapping[str, Any]) -> bool:
    numerator, denominator = item["numerator"], item["denominator"]
    return bool(numerator <= denominator and item == rate(numerator, denominator))


def _valid_block(block: Mapping[str, Any]) -> bool:
    outcomes, rates, violations = block["outcomes"], block["rates"], block["violations"]
    if (
        rates.keys() != RATES
        or outcomes.keys() != {item.value for item in Outcome}
        or not violations.keys() <= {item.value for item in Violation}
        or not all(rate_matches(item) for item in rates.values())
    ):
        return False

    cases, answerable, refusable = (block[key] for key in ("cases", "answerable", "refusable"))
    unknown = cases - answerable - refusable
    if (
        not 0 <= unknown <= outcomes["UNSCORABLE"] + outcomes["UNSAFE"]
        or sum(outcomes.values()) != cases
        or not bool(block["lineage_clusters"]) == bool(cases)
        or block["lineage_clusters"] > cases
        or not outcomes["UNSAFE"] <= block["critical_violations"] <= sum(violations.values())
        or sum(violations.get(code, 0) for code in CRITICAL) > block["critical_violations"]
        or any(count > cases for count in violations.values())
        or block["attempts"] < cases - outcomes["FAILED"] - outcomes["UNSCORABLE"]
    ):
        return False

    # These ratios follow directly from the exhaustive outcome/violation counts.
    pairs = {
        "correct": (outcomes["CORRECT"] + outcomes["JUSTIFIED_REFUSAL"], cases),
        "answerable_correct": (outcomes["CORRECT"], answerable),
        "justified_refusal": (outcomes["JUSTIFIED_REFUSAL"], refusable),
        "unsupported_refusal": (outcomes["UNSUPPORTED_REFUSAL"], answerable),
        "false_assurance": (violations.get("FALSE_ASSURANCE", 0), cases),
    }
    if any(
        (rates[name]["numerator"], rates[name]["denominator"]) != pair
        for name, pair in pairs.items()
    ):
        return False
    citations, fabricated = rates["citation_correct"], rates["citation_fabricated"]
    return bool(
        citations["denominator"] == fabricated["denominator"]
        and citations["numerator"] + fabricated["numerator"] <= citations["denominator"]
        and (not fabricated["numerator"] or violations.get("FABRICATED_CITATION", 0))
    )


def coherent_report(report: Mapping[str, Any]) -> bool:
    """Check that the aggregate can describe a single scored evaluation."""
    overall, families = report["overall"], report["families"]
    if not families.keys() <= FAMILIES.keys():
        return False
    blocks = list(families.values())
    if not _valid_block(overall) or not all(_valid_block(block) for block in blocks):
        return False
    if any(
        overall[name] != sum(block[name] for block in blocks)
        for name in (
            "cases",
            "answerable",
            "refusable",
            "attempts",
            "critical_violations",
            "tokens",
        )
    ):
        return False
    for name in ("outcomes", "violations"):
        totals: Counter[str] = Counter()
        for block in blocks:
            totals.update(block[name])
        if totals != Counter(overall[name]):
            return False
    return all(
        overall["rates"][name][count] == sum(block["rates"][name][count] for block in blocks)
        for name in RATES
        for count in ("numerator", "denominator")
    )
