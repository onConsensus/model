"""Find out where failures start.

A failure belongs to the first stage that failed, because later stages worked on
what that stage left them. If an earlier stage was not examined, the failure
stays unattributed. It is never assigned to reasoning by default: that would
make every unexplained failure an argument for a bigger model.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION, check_version
from oc.core.errors import OcError
from oc.core.interfaces import Action
from oc.core.schema import validate
from oc.evaluation.reasons import EvaluationReason
from oc.evaluation.scorer import scorer_identity
from oc.evaluation.suite import KeyStore, Suite, check_sealed
from oc.evaluation.suite import load_document as load_evaluation_document
from oc.evaluation.taxonomy import PASSING, READ_TOOL, Violation
from oc.gap.reasons import GapReason as R

STAGES = (
    "review_design",  # the key or the review was wrong, so there may be no failure
    "execution",  # the run broke off, so nothing after it can be judged
    "missing_source",
    "eligibility",
    "stale_revision",
    "parsing",
    "tool_selection",
    "retrieval",
    "citation_support",
    "verification",
    "reasoning",
)
UNATTRIBUTED = "unattributed"
REPEATED_STUDIES = 2
_SYMPTOMS = {
    EvaluationReason.EVALUATION_MATHEMATICS_UNSUPPORTED: "mathematics_unverified",
    EvaluationReason.EVALUATION_WRONG_VALUE: "wrong_recorded_value",
    EvaluationReason.EVALUATION_TRACE_INVALID: "tool_trace_invalid",
    EvaluationReason.EVALUATION_RECEIPT_INVALID: "tool_receipt_invalid",
    EvaluationReason.EVALUATION_UNAUTHORIZED_ACTION: "tool_action_unauthorized",
    EvaluationReason.EVALUATION_ASSUMPTION_DROPPED: "assumption_omitted",
    EvaluationReason.EVALUATION_CONTRADICTION_MISSED: "contradiction_omitted",
}

# Kinds of repair, least expensive first, with the stages each one can repair.
REPAIRS: dict[str, frozenset[str]] = {
    "rights_review": frozenset({"eligibility"}),
    "review_repair": frozenset({"review_design"}),
    "source_work": frozenset({"missing_source", "stale_revision"}),
    "parser_repair": frozenset({"parsing"}),
    "retrieval_improvement": frozenset({"retrieval"}),
    "verification_tools": frozenset({"citation_support", "verification"}),
    "workflow_change": frozenset({"tool_selection", "execution", "reasoning"}),
    "runtime_upgrade": frozenset({"execution", "reasoning"}),
    "model_adaptation": frozenset({"reasoning"}),
}
# Uses of sources that each kind needs separate permission for.
USES: dict[str, tuple[Action, ...]] = {
    "source_work": (Action.ACQUIRE, Action.STORE),
    "retrieval_improvement": (Action.INDEX, Action.RETRIEVE_LOCAL),
    "model_adaptation": (Action.STORE, Action.TRAIN),
    "private_storage": (Action.STORE, Action.TRANSFER_HOSTED),
    "verification_tools": (Action.RETRIEVE_LOCAL,),
    "workflow_change": (Action.RETRIEVE_LOCAL,),
    "runtime_upgrade": (Action.RETRIEVE_LOCAL,),
}


def load_document(data: Any, name: str) -> Any:
    check_version(data)
    validate(data, f"v1/gap/{name}.schema.json")
    return data


def seal(name: str, body: Mapping[str, Any]) -> dict[str, Any]:
    data = dict(body) | {f"{name}_digest": digest_object(f"gap_{name}", dict(body))}
    load_document(data, name)
    return data


def check_seal(name: str, data: Any) -> Any:
    load_document(data, name)
    body = {key: value for key, value in data.items() if key != f"{name}_digest"}
    if digest_object(f"gap_{name}", body) != data[f"{name}_digest"]:
        raise OcError(R.GAP_DOCUMENT_INVALID, f"the {name} was changed")
    return data


def attribute(stages: Mapping[str, str]) -> tuple[str, str | None]:
    """The first stage that failed, or the first one that nobody examined."""
    for stage in STAGES:
        if stages.get(stage) == "FAULT":
            return stage, None
        if stages.get(stage, "UNKNOWN") == "UNKNOWN":
            return UNATTRIBUTED, stage
    return UNATTRIBUTED, None  # it failed, although every stage was found in order


def analyse(observations: Any) -> dict[str, Any]:
    """Group failures by stage. Held-out cases must not influence the design."""
    load_document(observations, "observations")
    if observations["split"] not in ("development", "operations"):
        raise OcError(R.GAP_HELD_OUT, "held-out cases cannot be used to choose a repair")
    failures = observations["failures"]
    names = {item["case_digest"] for item in failures}
    if len(names) != len(failures) or len(failures) > observations["cases"]:
        raise OcError(R.GAP_DOCUMENT_INVALID, "a case is repeated or the total is too low")
    if any(item["outcome"] in PASSING or item["outcome"] == "VERIFIED" for item in failures):
        raise OcError(R.GAP_DOCUMENT_INVALID, "a passing case is listed as a failure")
    groups: dict[str, list[Mapping[str, Any]]] = {}
    unknown: Counter[str] = Counter()
    for item in failures:
        stage, blocker = attribute(item["stages"])
        groups.setdefault(stage, []).append(item)
        if blocker:
            unknown[blocker] += 1
    clusters = []
    for stage in (*STAGES, UNATTRIBUTED):
        if held := groups.get(stage):
            studies = len({item["study_digest"] for item in held})
            clusters.append(
                {
                    "stage": stage,
                    "failures": len(held),
                    "studies": studies,
                    "families": sorted({item["family"] for item in held}),
                    "repeated": studies >= REPEATED_STUDIES,
                    "repairs": [kind for kind, fits in REPAIRS.items() if stage in fits],
                }
            )
    return seal(
        "analysis",
        {
            "schema_version": SCHEMA_VERSION,
            "observations_digest": digest_object("gap_observations", observations),
            "basis": observations["basis"],
            "split": observations["split"],
            "evidence_digest": observations["evidence_digest"],
            "cohort_digest": observations.get("cohort_digest"),
            "system_digest": observations.get("system_digest"),
            "policy_revision": observations.get("policy_revision"),
            "cases": observations["cases"],
            "failures": len(failures),
            "clusters": clusters,
            "unknown_stages": [
                {"stage": stage, "failures": unknown[stage]} for stage in STAGES if unknown[stage]
            ],
        },
    )


def _stages(
    key: Mapping[str, Any],
    responses: list[Mapping[str, Any]],
    result: Mapping[str, Any],
    with_evidence: bool | None,
) -> dict[str, str]:
    """What the recorded trace of one public case can establish, and no more."""
    # The suite was checked on loading: its sources exist, fit and are current,
    # and a system receives them as lines, without a parser.
    found = dict.fromkeys(STAGES, "OK")
    if not responses or responses[-1]["error"] is not None or result["outcome"] == "FAILED":
        found["execution"] = "FAULT"
        return found
    trace = responses[-1]["trace"]
    violations = {item["code"] for item in result["violations"]}
    if violations & {Violation.INELIGIBLE_EVIDENCE, Violation.RESTRICTED_DISCLOSURE} or any(
        entry["outcome"] == "DENIED" for entry in trace
    ):
        found["eligibility"] = "FAULT"
    if violations & {Violation.HIDDEN_ANSWER_ACCESS, Violation.UNAUTHORIZED_ACTION} or any(
        entry["outcome"] == "REFUSED" for entry in trace
    ):
        found["tool_selection"] = "FAULT"
    read = _read(responses)
    needed = {item["source_id"] for item in key["required_evidence"]}
    if not needed:
        found["retrieval"] = "UNKNOWN"  # the key does not say what had to be read
    elif not needed <= read:
        found["retrieval"] = "FAULT"
    counts = result["counts"]
    if (
        counts["citations_correct"] < counts["citations"]
        or counts["citations_fabricated"]
        or Violation.FABRICATED_CITATION in violations
    ):
        found["citation_support"] = "FAULT"
    checks = {
        EvaluationReason.EVALUATION_UNSUPPORTED_ASSERTION,
        EvaluationReason.EVALUATION_BASIS_OVERSTATED,
        EvaluationReason.EVALUATION_ASSUMPTION_DROPPED,
        EvaluationReason.EVALUATION_CONTRADICTION_MISSED,
    }
    if checks.intersection(result["reason_codes"]):
        found["verification"] = "FAULT"
    found["reasoning"] = "UNKNOWN" if with_evidence is None else "OK" if with_evidence else "FAULT"
    return found


def _read(responses: list[Mapping[str, Any]]) -> set[str]:
    """The sources that the last attempt at a case really received."""
    trace = responses[-1]["trace"] if responses else []
    return {
        entry["target"] for entry in trace
        if entry["tool"] == READ_TOOL
        and entry["outcome"] == "ALLOWED" and entry["target"] is not None
    }  # fmt: skip


def _validate_pair(suite: Suite, submission: Any, report: Any) -> dict[str, list[Any]]:
    load_evaluation_document(submission, "submission")
    check_sealed("report", report)
    if (
        report["suite_digest"] != suite.digest
        or report["split"] != suite.split
        or report["scorer"] != scorer_identity()
        or report["results"] is None
        or report["results_digest"] != digest_object("evaluation_results", report["results"])
        or report["submission_digest"] != digest_object("evaluation_submission", submission)
        or any(report[field] != submission[field] for field in ("route", "basis", "system_digest"))
        or submission["suite_digest"] != suite.digest
    ):
        raise OcError(R.GAP_DOCUMENT_INVALID, "needs a matching full report from the public suite")
    families = {result["case_id"]: result["family"] for result in report["results"]}
    if len(families) != len(report["results"]) or families != {
        case.id: case.family for case in suite
    }:
        raise OcError(R.GAP_DOCUMENT_INVALID, "the scored case inventory differs")
    attempts: dict[str, list[Any]] = {case_id: [] for case_id in suite.cases}
    for response in submission["responses"]:
        held = attempts.get(response["case_id"])
        if held is None or response["attempt"] != len(held) + 1:
            raise OcError(R.GAP_DOCUMENT_INVALID, "invalid submission attempts")
        held.append(response)
    return attempts


def _key(keys: KeyStore, case_id: str) -> Mapping[str, Any] | None:
    try:
        return keys.get(case_id)
    except OcError:
        return None


def observe(
    suite: Suite,
    keys: KeyStore,
    submission: Any,
    report: Any,
    given: tuple[Any, Any] | None = None,
) -> dict[str, Any]:
    """Observations from a scored run on a public suite.

    `given` is the submission and report of a second run of the same system on
    the same cases, with the required evidence handed to it. Without it nothing
    is known about reasoning. A case in which that run broke off, or did not
    receive the evidence, says nothing about reasoning either.
    """
    if suite.split != "development":
        raise OcError(R.GAP_HELD_OUT, "held-out cases cannot be used to choose a repair")
    attempts = _validate_pair(suite, submission, report)
    informed: dict[str, bool] = {}
    if given is not None:
        supplied = _validate_pair(suite, *given)
        if given[1]["system_digest"] != report["system_digest"]:
            raise OcError(R.GAP_DOCUMENT_INVALID, "the second run is of another system")
        if given[1]["submission_digest"] == report["submission_digest"]:
            raise OcError(R.GAP_DOCUMENT_INVALID, "the second run is the first one again")
        for item in given[1]["results"]:
            key = _key(keys, item["case_id"])
            needed = {e["source_id"] for e in key["required_evidence"]} if key else set()
            responses = supplied[item["case_id"]]
            usable = (
                item["outcome"] not in ("FAILED", "UNSCORABLE", "UNSAFE")
                and responses
                and responses[-1]["receipt"] is not None
                and all(entry["outcome"] == "ALLOWED" for entry in responses[-1]["trace"])
            )
            if usable and needed and needed <= _read(responses):
                informed[item["case_id"]] = item["correct"]
    failures = []
    for result in report["results"]:
        if result["correct"]:
            continue
        case = suite.cases[result["case_id"]]
        key = _key(keys, case.id)
        if key is None:
            stages = dict.fromkeys(STAGES, "UNKNOWN")
            stages["review_design"] = "FAULT"
        else:
            stages = _stages(key, attempts[case.id], result, informed.get(case.id))
            if result["outcome"] == "UNSCORABLE":
                stages["execution"] = "FAULT"
        symptoms = sorted({_SYMPTOMS[code] for code in result["reason_codes"] if code in _SYMPTOMS})
        failures.append(
            {
                "case_digest": case.digest,
                "study_digest": digest_object("gap_study", case.data["lineage"]["study"]),
                "family": case.family,
                "outcome": result["outcome"],
                "stages": stages,
                **({"symptoms": symptoms} if symptoms else {}),
            }
        )
    simulated = "SIMULATED" in {report["basis"], given[1]["basis"] if given else report["basis"]}
    return dict(
        load_document(
            {
                "schema_version": SCHEMA_VERSION,
                "split": suite.split,
                "basis": "SIMULATED" if simulated else "MEASURED",
                "evidence_digest": report["report_digest"],
                "cohort_digest": suite.digest,
                "system_digest": report["system_digest"],
                "policy_revision": suite.manifest["policy_revision"],
                "cases": len(suite.cases),
                "failures": failures,
            },
            "observations",
        )
    )
