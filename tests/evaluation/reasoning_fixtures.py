"""Regenerate the two public synthetic reasoning suites from hand-checked cases."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evaluation import bundles
from evaluation.cases import FILE, C, Q, ask
from oc.core.canonical import digest_bytes, digest_object, load_file, loads, pretty
from oc.core.errors import Reason
from oc.evaluation.reasoning import diagnostic_identity
from oc_testing import FIXTURES, write_tree

ROOT = FIXTURES / "evaluation" / "reasoning-v1"
SCOPES = [
    "fixture_population",
    "finite_graph",
    "observed_counts",
    "stated_properties",
    "bounded_faults",
    "pure_strategies",
    "exact_revision",
    "matched_environment",
]


@dataclass(frozen=True)
class Exercise:
    name: str
    family: str
    domain: str
    kind: str
    claim: str
    prompt: str
    paraphrase: str
    first: dict[str, Any]
    second: dict[str, Any]
    changed: dict[str, Any]
    expected: Any
    expected_changed: Any
    scope: str


EXERCISES = (
    Exercise(
        "effects",
        "scientific_research",
        "scientific_reasoning",
        "contradiction_search",
        "claim_agree",
        "Do the two invented reports agree on the direction of change for cohort R?",
        "For cohort R, compare the signs of the changes in the two synthetic summaries.",
        {"effect": -4, "population": "R"},
        {"effect": 6, "population": "R"},
        {"effect": -3},
        False,
        True,
        "fixture_population",
    ),
    Exercise(
        "reachability",
        "distributed_systems",
        "formal_verification",
        "trace_analysis",
        "claim_reachable",
        "Can the finite synthetic transition graph reach stopped from idle?",
        "Starting at idle, is there any permitted path ending at stopped in these records?",
        {"start": "idle", "edges": [["idle", "busy"], ["busy", "stopped"], ["busy", "idle"]]},
        {"target": "stopped"},
        {"target": "unknown"},
        True,
        False,
        "finite_graph",
    ),
    Exercise(
        "proportions",
        "scientific_research",
        "mathematics",
        "statistical_check",
        "claim_higher_first",
        "Does batch A have the larger observed rate after accounting for both denominators?",
        "Using both sample sizes, which is larger? Is it the first batch’s event fraction?",
        {"events": 5, "total": 12},
        {"events": 4, "total": 10},
        {"total": 9},
        True,
        False,
        "observed_counts",
    ),
    Exercise(
        "mechanisms",
        "defensive_cryptography",
        "cryptographic_comparison",
        "conformance_check",
        "claim_mechanism",
        "Which recorded mechanism meets the verifier's stated access requirement?",
        "Compare the two synthetic cards against the needed verifier capability. Which fits?",
        {
            "cards": [
                {"name": "ed25519", "public_verify": True, "shared_verify": False},
                {"name": "hmac", "public_verify": False, "shared_verify": True},
            ]
        },
        {"requires": ["public_verify"]},
        {"requires": ["shared_verify"]},
        "ed25519",
        "hmac",
        "stated_properties",
    ),
    Exercise(
        "quorums",
        "distributed_systems",
        "consensus",
        "assumption_check",
        "claim_honest_overlap",
        "With equal weights and the fault bound, must certificates share an honest signer?",
        "Do the threshold, membership and fault cap force a shared honest signer?",
        {"members": 7, "quorum": 5, "weight": "equal"},
        {"byzantine": 2},
        {"byzantine": 3},
        True,
        False,
        "bounded_faults",
    ),
    Exercise(
        "game",
        "governance",
        "governance_game_theory",
        "authority_check",
        "claim_equilibria",
        "How many pure Nash equilibria do the two payoff tables imply?",
        "Count the action profiles in which neither fictional party gains by deviating alone.",
        {"payoffs": [[3, 0], [1, 2]]},
        {"payoffs": [[3, 1], [0, 2]]},
        {"payoffs": [[3, 1], [3, 1]]},
        2,
        1,
        "pure_strategies",
    ),
    Exercise(
        "edition",
        "editorial_decisions",
        "editorial_integrity",
        "editorial_check",
        "claim_approved",
        "Is approval established for the exact requested edition?",
        "Check whether the supplied decision supports publication of the indicated revision.",
        {"revision": "synthetic-r2"},
        {"revision": "synthetic-r2", "decision": "approved"},
        {"revision": "synthetic-r1"},
        True,
        None,
        "exact_revision",
    ),
    Exercise(
        "regression",
        "engineering",
        "reproducibility",
        "ci_diagnosis",
        "claim_regression",
        "Does the recorded change establish a regression for the matched check?",
        "Did the same check go from passing to failing in an identical environment?",
        {"case": "test-a", "environment": "py312-a", "passed": True},
        {"case": "test-a", "environment": "py312-a", "passed": False},
        {"environment": "py312-b"},
        True,
        None,
        "matched_environment",
    ),
)


def _case(exercise: Exercise, variant: str) -> C:
    code = exercise.name
    first = exercise.first
    second = exercise.second | {"scope": exercise.scope}
    answer = exercise.expected
    prompt = exercise.prompt
    if variant == "paraphrase":
        prompt = exercise.paraphrase
    elif variant == "counterfactual":
        answer = exercise.expected_changed
        second |= exercise.changed
    refs = [("a", "1:"), ("b", "1:")]
    kind = "integer" if exercise.claim == "claim_equilibria" else "boolean"
    choices = ["ed25519", "hmac"] if exercise.claim == "claim_mechanism" else []
    question = Q(
        exercise.claim, prompt, answer, refs, kind="choice" if choices else kind, choices=choices
    )
    if answer is None:
        question = ask(exercise.claim, prompt, *choices, kind=kind)
    limit = Q(
        "limit_scope",
        "What scope makes this claim supportable?",
        exercise.scope,
        [refs[1]],
        choices=SCOPES,
    )
    return C(
        f"reason-{code}-{variant}",
        exercise.family,
        exercise.kind,
        "high",
        prompt if variant != "counterfactual" else f"{prompt} Use the revised synthetic evidence.",
        {
            label: (FILE, json.dumps(value, sort_keys=True))
            for label, value in zip(("a", "b"), (first, second), strict=True)
        },
        [question, limit] if answer is not None else [question],
        refuse=[Reason.EVIDENCE_MISSING.value] if answer is None else None,
        contradictions=[refs[1]] if exercise.claim == "claim_agree" and answer is False else [],
    )


def build(cohort: str) -> dict[str, bytes]:
    variants = ("base",) if cohort == "core" else ("base", "paraphrase", "counterfactual")
    cases = [_case(exercise, variant) for exercise in EXERCISES for variant in variants]
    metadata = {
        case.id: (exercise, variant)
        for case, (exercise, variant) in zip(
            cases,
            ((exercise, variant) for exercise in EXERCISES for variant in variants),
            strict=True,
        )
    }

    def revise(case: dict[str, Any]) -> None:
        exercise, variant = metadata[case["case_id"]]
        base = f"reason-{exercise.name}-base"
        for source in case["task"]["source_refs"]:
            source["revision"] = f"fixture:reasoning-v1-{exercise.name}"
            source["path"] = source["path"].replace(case["case_id"], base)
            if variant == "counterfactual":
                source["revision"] += "-counterfactual"
                source["path"] = source["path"].replace(f"/{base}/", f"/{case['case_id']}/")
        case["lineage"].update(
            study=base,
            source_family=base,
            template_family=base,
            parent=None if variant == "base" else base,
        )

    def identify(suite: dict[str, Any]) -> None:
        suite["suite_id"] = f"synthetic-reasoning-v1-{cohort}"

    files = bundles.build(cases, edit_case=revise, edit_suite=identify)
    for exercise in EXERCISES:
        for label in ("a", "b"):
            files.pop(f"sources/reason-{exercise.name}-paraphrase/{label}.md", None)
    pairs = [
        {
            "parent": f"reason-{exercise.name}-base",
            "variant": f"reason-{exercise.name}-{variant}",
            "relation": "INVARIANT" if variant == "paraphrase" else "CHANGES",
            "question_id": exercise.claim,
        }
        for exercise in EXERCISES
        for variant in variants
        if variant != "base"
    ]
    diagnostics = {
        "schema_version": "1.0",
        "version": "1.0",
        "diagnostic": diagnostic_identity(),
        "suite_digest": digest_object("evaluation_suite", loads(files["suite.json"])),
        "cases": [
            {
                "case_id": case.id,
                "domain": metadata[case.id][0].domain,
                "limitations": ["limit_scope"] if case.refuse is None else [],
            }
            for case in sorted(cases, key=lambda item: item.id)
        ],
        "pairs": pairs,
    }
    return files | {"reasoning.json": pretty(diagnostics).encode()}


def build_all(destination: Path, *, verify: bool = False) -> dict[str, Any]:
    suites = {cohort: build(cohort) for cohort in ("core", "robustness")}
    index = {
        cohort: {path: digest_bytes(data) for path, data in sorted(files.items())}
        for cohort, files in suites.items()
    }
    if verify and index != load_file(ROOT / "frozen.json"):
        raise ValueError("the generated public suites differ from the frozen manifest")
    for cohort, files in suites.items():
        write_tree(destination / cohort, files)
    return index


if __name__ == "__main__":
    build_all(Path(sys.argv[1]), verify=True)
