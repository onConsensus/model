"""Custodian-side coverage and cohort commitments from permitted metadata only."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION
from oc.core.errors import OcError
from oc.evaluation.taxonomy import FAMILIES
from oc.qualification.assurance import check_inventory
from oc.qualification.documents import load_document, seal, suite_plan
from oc.qualification.reasons import QualificationReason as R

DIFFICULTY = ("foundational", "applied", "multi_step")


def build_profile(
    protocol: Any,
    lineages: Mapping[str, Any],
    classified: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return sanitized profile and leakage report. Accepts no prompts or answers."""
    load_document(classified, "classification")
    leakage = check_inventory(protocol, lineages)
    artifacts = protocol["datasets"]
    if len({item["artifact_digest"] for item in artifacts.values()}) != len(artifacts):
        raise OcError(R.QUALIFICATION_CONTAMINATED, "multiple splits name the same artifact")
    if any(
        row["source_digests"] and (not row.get("source_paths") or not row.get("source_revisions"))
        for manifest in lineages.values()
        for row in manifest["items"]
    ):
        raise OcError(R.QUALIFICATION_LEAK_CHECK_MISSING, "source lineage metadata is incomplete")
    if leakage["outcome"] != "CLEAN":
        raise OcError(R.QUALIFICATION_CONTAMINATED, "the metadata audit found overlap")
    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "protocol_digest": protocol["protocol_digest"],
        "contamination_digest": leakage["contamination_digest"],
    }
    for split in ("qualification", "reserve"):
        items = {item["item_id"] for item in lineages[split]["items"]}
        rows = classified[split]
        named = {row["item_id"] for row in rows}
        if named != items or len(named) != len(rows):
            raise OcError(
                R.QUALIFICATION_COVERAGE_INVALID, "classification must cover the exact roster"
            )
        output = {}
        for family in FAMILIES:
            members = [row for row in rows if row["family"] == family]
            levels = Counter(row["difficulty"] for row in members)
            output[family] = {
                "cases": len(members),
                "task_types": dict(Counter(row["task_type"] for row in members)),
                "difficulty": {level: levels[level] for level in DIFFICULTY},
            }
        body[split] = output
        body[f"{split}_case_set_digest"] = digest_object(
            "qualification_case_set", [artifacts[split]["artifact_digest"], sorted(items)]
        )
    return seal("profile", body), leakage


def matches_profile(
    profile: Mapping[str, Any],
    custody: Mapping[str, Any],
    protocol: Mapping[str, Any],
    audit: Mapping[str, Any],
) -> bool:
    """Check coverage against signed custody counts and scoped metadata audit."""
    if (
        custody.get("profile_digest") != profile["profile_digest"]
        or profile["protocol_digest"] != protocol["protocol_digest"]
        or profile["contamination_digest"] != audit["contamination_digest"]
        or profile["qualification_case_set_digest"] == profile["reserve_case_set_digest"]
    ):
        return False
    plan = suite_plan()
    for split in ("qualification", "reserve"):
        blocks = profile[split]
        if blocks.keys() != FAMILIES.keys():
            return False
        for family, block in blocks.items():
            cases, tasks, levels = (block[key] for key in ("cases", "task_types", "difficulty"))
            if (
                sum(tasks.values()) != cases
                or sum(levels.values()) != cases
                or tasks.keys() - plan["families"][family]["task_types"].keys()
            ):
                return False
            if split == "qualification":
                held = custody["composition"].get(family, {})
                if (
                    cases != held.get("cases")
                    or tasks != held.get("task_types")
                    or any(levels[level] < 1 for level in DIFFICULTY)
                ):
                    return False
            elif cases < custody["reserve_cases_per_family"]:
                return False
        if sum(block["cases"] for block in blocks.values()) != audit["splits"].get(split):
            return False
    return True
