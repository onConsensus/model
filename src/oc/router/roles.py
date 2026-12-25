"""Specialist roles and the operations they cover.

An operation is the unit of routing. It names the role that owns it, the exact
tool that answers it if there is one, and what a model would need otherwise.
The table is data so that a reviewer can check it; nothing is inferred from the
wording of a question.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Mode(StrEnum):
    EXACT = "exact"  # only a deterministic tool may answer
    ASSISTED = "assisted"  # a qualified model may draft; a person reviews
    HUMAN = "human"  # never routed


@dataclass(frozen=True, slots=True)
class Role:
    """`tools` is everything the role may use. No role has an approving tool."""

    id: str
    tools: frozenset[str]


@dataclass(frozen=True, slots=True)
class Operation:
    """For EXACT, `tool` answers. For ASSISTED, `tool` gives the model its evidence."""

    id: str
    role: str
    mode: Mode
    tool: str | None
    capabilities: frozenset[str] = frozenset()


def _role(name: str, *tools: str) -> tuple[str, Role]:
    return name, Role(name, frozenset(tools))


ROLES: dict[str, Role] = dict(
    (
        _role("distributed_systems", "system.assumptions", "claim.explain", "retrieve"),
        _role("consensus", "trace.explain", "claim.explain", "retrieve"),
        _role("defensive_cryptography", "crypto.conformance", "claim.explain", "retrieve"),
        _role("formal_reasoning", "proof.check", "claim.explain", "retrieve"),
        _role("statistics", "statistics.check", "claim.explain", "retrieve"),
        _role("literature", "retrieve", "citation.check"),
        _role("fact_checking", "claim.explain", "citation.check", "retrieve"),
        _role("technical_editing", "citation.check", "retrieve"),
        _role("reproducibility", "package.verify", "claim.explain", "retrieve"),
        _role("software", "engineering.diagnose", "engineering.impact", "sandbox.test", "retrieve"),
        _role("security", "sandbox.test", "engineering.impact", "retrieve"),
    )
)

_E, _A, _H = Mode.EXACT, Mode.ASSISTED, Mode.HUMAN
_CITES = frozenset({"citations"})
_CODE = frozenset({"citations", "code"})

OPERATIONS: dict[str, Operation] = {
    operation.id: operation
    for operation in (
        # Exact answers. These work with no model on the machine.
        Operation("claim.explain", "fact_checking", _E, "claim.explain"),
        Operation("citation.check", "literature", _E, "citation.check"),
        Operation("package.verify", "reproducibility", _E, "package.verify"),
        Operation("statistics.check", "statistics", _E, "statistics.check"),
        Operation("proof.check", "formal_reasoning", _E, "proof.check"),
        Operation("trace.explain", "consensus", _E, "trace.explain"),
        Operation("crypto.conformance", "defensive_cryptography", _E, "crypto.conformance"),
        Operation("change.impact", "software", _E, "engineering.impact"),
        Operation("ci.diagnose", "software", _E, "engineering.diagnose"),
        # Drafts for a person to review.
        Operation("literature.summarize", "literature", _A, "retrieve", _CITES),
        Operation("system.compare", "distributed_systems", _A, "retrieve", _CITES),
        Operation("consensus.explain", "consensus", _A, "retrieve", _CITES),
        Operation("crypto.explain", "defensive_cryptography", _A, "retrieve", _CITES),
        Operation("proof.outline", "formal_reasoning", _A, "retrieve", _CITES),
        Operation("statistics.explain", "statistics", _A, "retrieve", _CITES),
        Operation("edit.suggest", "technical_editing", _A, "retrieve", _CITES),
        Operation("patch.draft", "software", _A, "retrieve", _CODE),
        Operation("security.review", "security", _A, "retrieve", _CODE),
        # Reserved for people.
        Operation("claim.approve", "fact_checking", _H, None),
        Operation("edition.release", "reproducibility", _H, None),
        Operation("patch.merge", "software", _H, None),
        Operation("rights.interpret", "literature", _H, None),
    )
}

CAPABILITIES = frozenset(
    {"citations", "code", "embeddings", "json_output", "reranking", "tool_use"}
)
