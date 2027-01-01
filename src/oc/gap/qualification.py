"""Read only the aggregate #30 decision and exact human review references."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from oc.core.contracts import parse_time
from oc.core.errors import OcError
from oc.core.interfaces import ReviewRegistry
from oc.qualification.documents import check_seal

_CHECKS = frozenset(
    {
        "candidate.unchanged",
        "run.authorized",
        "run.receipt",
        "result",
        "leakage",
        "criteria.critical_violations",
    }
)


def check_verdict(verdict: Any) -> None:
    """Validate the entire receipt against the installed #30 contract."""
    check_seal("verdict", verdict)


def eligible(
    verdict: Mapping[str, Any] | None,
    plan: Mapping[str, Any],
    analysis: Mapping[str, Any],
    reviews: ReviewRegistry | None,
    as_of: str,
) -> bool:
    binding = plan.get("qualification")
    if verdict is None or binding is None or reviews is None:
        return False
    frozen = binding.get("freeze")
    try:
        check_seal("freeze", frozen)
    except OcError:
        return False
    components = frozen["components"]
    now = parse_time(as_of)
    issued = parse_time(verdict["as_of"])
    frozen_on = parse_time(frozen["frozen_on"])
    run = verdict.get("run_digest")
    if (
        verdict["outcome"] != "PROPOSE_SUPERVISED_USE"
        or not components.get("protocol")
        or not run
        or not frozen_on <= issued <= now
        or parse_time(binding["expires"]) <= now
        or binding["freeze_digest"] != verdict["freeze_digest"]
        or frozen["freeze_digest"] != verdict["freeze_digest"]
        or binding["verdict_digest"] != verdict["verdict_digest"]
        or binding["run_digest"] != run
        or binding["system_digest"] != analysis.get("system_digest")
        or components["system"] != binding["system_digest"]
        or components["policy"] != analysis.get("policy_revision")
        or not all(
            verdict[field]
            for field in ("report_digest", "baseline_report_digest", "custody_digest")
        )
        or not all(item["outcome"] == "PASS" for item in verdict["checks"])
        or not _CHECKS
        <= {item["check"] for item in verdict["checks"] if item["scope"] == "overall"}
    ):
        return False

    def signers(kind: str, role: str, subject: str, *, owner: bool = False) -> set[str]:
        return {
            item.identity_ref
            for item in reviews.decisions(subject, as_of)
            if item.decision_type == kind
            and item.role == role
            and item.subject_digest == subject
            and (
                issued <= parse_time(item.decided_at)
                if owner
                else frozen_on <= parse_time(item.decided_at) <= issued
            )
            and parse_time(item.decided_at) <= now
            and (item.expires is None or now < parse_time(item.expires))
        }

    evaluators = signers("qualification_result", "verifier", run)
    owners = signers("supervised_use", "release_owner", verdict["verdict_digest"], owner=True)
    return bool(evaluators - set(frozen["implementers"]) and owners - evaluators)
