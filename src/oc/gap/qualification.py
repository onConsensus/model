"""Read only the aggregate #30 decision and exact human review references."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from oc.core.canonical import DIGEST_PATTERN, digest_object
from oc.core.contracts import parse_time
from oc.core.errors import OcError
from oc.core.interfaces import ReviewRegistry
from oc.gap.reasons import GapReason as R
from oc.qualification.documents import check_seal

_RUN_FIELDS = frozenset({"run_digest", "baseline_metrics", "reviewer_corrections"})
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
    """Check the base verdict and the commitment to the additive #30 fields."""
    if not isinstance(verdict, dict) or not _RUN_FIELDS.intersection(verdict):
        check_seal("verdict", verdict)
        return
    body = {key: value for key, value in verdict.items() if key != "verdict_digest"}
    if digest_object("qualification_verdict", body) != verdict.get("verdict_digest"):
        raise OcError(R.GAP_DOCUMENT_INVALID, "the qualification verdict has changed")
    run = verdict.get("run_digest")
    if run is not None and (not isinstance(run, str) or not DIGEST_PATTERN.fullmatch(run)):
        raise OcError(R.GAP_DOCUMENT_INVALID, "the qualification run digest is invalid")
    base = {key: val for key, val in body.items() if key not in _RUN_FIELDS}
    check_seal("verdict", base | {"verdict_digest": digest_object("qualification_verdict", base)})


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
    if not isinstance(frozen, dict) or not isinstance(components := frozen.get("components"), dict):
        return False
    protocol = components.get("protocol")
    if not isinstance(protocol, str) or not DIGEST_PATTERN.fullmatch(protocol):
        return False
    body = {key: value for key, value in frozen.items() if key != "freeze_digest"}
    if digest_object("qualification_freeze", body) != frozen.get("freeze_digest"):
        return False
    base = body | {"components": {key: val for key, val in components.items() if key != "protocol"}}
    check_seal("freeze", base | {"freeze_digest": digest_object("qualification_freeze", base)})
    now = parse_time(as_of)
    issued = parse_time(verdict["as_of"])
    run = verdict.get("run_digest")
    if (
        verdict["outcome"] != "PROPOSE_SUPERVISED_USE"
        or not run
        or issued > now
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
        or not _CHECKS <= {item["check"] for item in verdict["checks"]}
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
                else parse_time(item.decided_at) <= issued
            )
            and parse_time(item.decided_at) <= now
            and (item.expires is None or now < parse_time(item.expires))
        }

    evaluators = signers("qualification_result", "verifier", run)
    owners = signers("supervised_use", "release_owner", verdict["verdict_digest"], owner=True)
    return bool(evaluators and owners - evaluators)
