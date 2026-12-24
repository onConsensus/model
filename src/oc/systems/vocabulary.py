"""What each kind of card must state, and the values that may be compared.

Statements are written for people. Only the tokens listed here are compared,
because two sentences that look alike can describe different assumptions.
"""

from __future__ import annotations

from collections.abc import Mapping

FACETS: Mapping[str, tuple[str, ...]] = {
    "protocol": (
        "problem",
        "fault_model",
        "safety_timing",
        "progress_timing",
        "membership",
        "quorum",
        "adversary",
        "safety",
        "progress",
        "finality",
        "cost",
        "failure_boundary",
        "recovery",
    ),
    "concept": ("definition", "establishes", "does_not_establish"),
    "consistency": ("definition", "establishes", "does_not_establish"),
    "theorem": ("problem", "fault_model", "timing", "establishes", "does_not_establish"),
    "mechanism": ("problem", "assumptions", "safety", "progress", "failure_boundary"),
    "governance": (
        "problem",
        "electorate",
        "weighting",
        "decision_rule",
        "tie_rule",
        "delegation",
        "participation",
        "authority",
        "minority_protection",
        "appeal",
        "capture",
    ),
    "primitive": (
        "statement",
        "intended_use",
        "trust_setup",
        "scope",
        "proof_assumptions",
        "lifecycle",
        "library_version",
        "input_format",
        "interoperability",
        "disclosure",
    ),
}

TIMING = frozenset(
    {
        "ASYNCHRONOUS",
        "FAILURE_DETECTOR",
        "PARTIAL_SYNCHRONY",
        "SYNCHRONOUS",
        "TIMEOUTS",
        "TIMING_REQUIREMENT",
    }
)

# Facets whose tokens come from a closed list. A new token is a contract change.
TOKENS: Mapping[str, frozenset[str]] = {
    "fault_model": frozenset({"CRASH", "BYZANTINE", "PARTITION"}),
    "safety_timing": TIMING,
    "progress_timing": TIMING,
    "timing": TIMING,
    "membership": frozenset(
        {
            "EFFECTIVE_ON_APPEND",
            "EFFECTIVE_ON_APPLY",
            "FIXED",
            "OPEN",
            "RECONFIGURABLE",
            "STAKE",
        }
    ),
    "quorum": frozenset(
        {
            "ACCUMULATED_WORK",
            "BYZANTINE_TWO_THIRDS",
            "INTERSECTING",
            "JOINT_MAJORITIES",
            "MAJORITY",
            "STAKE_LOTTERY",
            "WEIGHTED_TWO_THIRDS",
        }
    ),
}

# Facets a guarantee rests on, for the two questions people ask most.
SAFETY_ASSUMPTIONS = ("fault_model", "safety_timing", "membership", "quorum")
PROGRESS_ASSUMPTIONS = ("fault_model", "progress_timing", "membership", "quorum")
