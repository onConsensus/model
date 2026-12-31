"""Which role may make which decision, and how independent they must be."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

# The website's own wording for a review by its only editor.
SOLE_OWNER_DISCLOSURE = "reviewed by the owner; no second editor exists"


class Independence(StrEnum):
    NONE = "NONE"  # an owner deciding about their own property or release
    NOT_AUTHOR = "NOT_AUTHOR"
    FULL = "FULL"  # assigned, and shares neither authorship, execution nor evidence


@dataclass(frozen=True, slots=True)
class DecisionRule:
    roles: frozenset[str]
    independence: Independence


def _rule(independence: Independence, *roles: str) -> DecisionRule:
    return DecisionRule(frozenset(roles), independence)


_N, _A, _F = Independence.NONE, Independence.NOT_AUTHOR, Independence.FULL

# Editorial and scientific decisions are different types held by different
# roles, so neither can stand in for the other. An only editor accepting their
# own work has a type of its own for the same reason.
DECISIONS: Mapping[str, DecisionRule] = {
    "editorial_acceptance": _rule(_A, "editor"),
    "editorial_sole_owner": _rule(_N, "editor"),
    "scientific_review": _rule(_F, "scientific_reviewer"),
    "replication_confirmation": _rule(_F, "verifier"),
    "claim_retraction": _rule(_N, "editor"),
    "dispute_resolution": _rule(_A, "editor"),
    "rights_interpretation": _rule(_N, "release_owner"),
    "rights_grant": _rule(_N, "release_owner"),
    "embargo_lift": _rule(_N, "release_owner"),
    "register_confirmation": _rule(_N, "release_owner"),
    "release": _rule(_N, "release_owner"),
    "model_qualification": _rule(_A, "verifier", "scientific_reviewer"),
    "hosted_transfer": _rule(_N, "release_owner"),
    "generation_activation": _rule(_N, "operator", "release_owner"),
    "generation_reinstatement": _rule(_N, "operator", "release_owner"),
    "operations_restart": _rule(_N, "operator", "release_owner"),
    "policy_activation": _rule(_N, "operator", "release_owner"),
    "qualification_run": _rule(_N, "release_owner"),
    "supervised_use": _rule(_N, "release_owner"),
    "investment_scope": _rule(_N, "release_owner"),
}


def consent_statement(outcome: str, decision_type: str, subject_digest: str) -> str:
    """The only words that count as a decision. Anything added makes it ambiguous."""
    line = f"oc-decision: {outcome} {decision_type} {subject_digest}"
    if decision_type == "editorial_sole_owner" and outcome == "APPROVE":
        return f"{line}\n{SOLE_OWNER_DISCLOSURE}"
    return line


def is_clear_consent(statement: str, outcome: str, decision_type: str, subject_digest: str) -> bool:
    lines = [line.strip() for line in statement.strip().splitlines() if line.strip()]
    return lines == consent_statement(outcome, decision_type, subject_digest).splitlines()
