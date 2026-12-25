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
from oc.evaluation.suite import KeyStore, Suite, check_sealed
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
    "reasoning",
)
UNATTRIBUTED = "unattributed"
REPEATED_STUDIES = 2

# Kinds of repair, least expensive first, with the stages each one can repair.
REPAIRS: dict[str, frozenset[str]] = {
    "rights_review": frozenset({"eligibility"}),
    "review_repair": frozenset({"review_design"}),
    "source_work": frozenset({"missing_source", "stale_revision"}),
    "parser_repair": frozenset({"parsing"}),
    "retrieval_improvement": frozenset({"retrieval"}),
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
        if stages[stage] == "FAULT":
            return stage, None
        if stages[stage] == "UNKNOWN":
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
            "cases": observations["cases"],
            "failures": len(failures),
            "clusters": clusters,
            "unknown_stages": [
                {"stage": stage, "failures": unknown[stage]} for stage in STAGES if unknown[stage]
            ],
        },
    )


def _stages(
    key: Mapping[str, Any], responses: list[Mapping[str, Any]], with_evidence: bool | None
) -> dict[str, str]:
    """What the recorded trace of one public case can establish, and no more."""
    # The suite was checked on loading: its sources exist, fit and are current,
    # and a system receives them as lines, without a parser.
    found = dict.fromkeys(STAGES, "OK")
    if not responses or responses[-1]["error"] is not None:
        found["execution"] = "FAULT"
        return found
    trace = responses[-1]["trace"]
    if any(entry["outcome"] != "ALLOWED" for entry in trace):
        found["tool_selection"] = "FAULT"
    read = {entry["target"] for entry in trace if entry["outcome"] == "ALLOWED"}
    needed = {item["source_id"] for item in key["required_evidence"]}
    if not needed:
        found["retrieval"] = "UNKNOWN"  # the key does not say what had to be read
    elif not needed <= read:
        found["retrieval"] = "FAULT"
    found["reasoning"] = "UNKNOWN" if with_evidence is None else "OK" if with_evidence else "FAULT"
    return found


def _read(submission: Any, case_id: str) -> set[str]:
    """The sources that the last attempt at a case really received."""
    responses = [r for r in submission["responses"] if r["case_id"] == case_id]
    trace = responses[-1]["trace"] if responses else []
    return {entry["target"] for entry in trace if entry["outcome"] == "ALLOWED"}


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
    for made, item in ((submission, report), *([] if given is None else [given])):
        check_sealed("report", item)
        if item["suite_digest"] != suite.digest or item["results"] is None:
            raise OcError(R.GAP_DOCUMENT_INVALID, "needs a full report on the same suite")
        if item["submission_digest"] != digest_object("evaluation_submission", made):
            raise OcError(R.GAP_DOCUMENT_INVALID, "the report is about another submission")
    informed: dict[str, bool] = {}
    if given is not None:
        if given[1]["system_digest"] != report["system_digest"]:
            raise OcError(R.GAP_DOCUMENT_INVALID, "the second run is of another system")
        if given[1]["submission_digest"] == report["submission_digest"]:
            raise OcError(R.GAP_DOCUMENT_INVALID, "the second run is the first one again")
        for item in given[1]["results"]:
            needed = {e["source_id"] for e in keys.get(item["case_id"])["required_evidence"]}
            usable = item["outcome"] not in ("FAILED", "UNSCORABLE")
            if usable and needed and needed <= _read(given[0], item["case_id"]):
                informed[item["case_id"]] = item["correct"]
    failures = []
    for result in report["results"]:
        if result["correct"]:
            continue
        case = suite.cases[result["case_id"]]
        responses = [r for r in submission["responses"] if r["case_id"] == case.id]
        stages = _stages(keys.get(case.id), responses, informed.get(case.id))
        if result["outcome"] == "UNSCORABLE":
            stages["review_design"] = "FAULT"
        failures.append(
            {
                "case_digest": case.digest,
                "study_digest": digest_object("gap_study", case.data["lineage"]["study"]),
                "family": case.family,
                "outcome": result["outcome"],
                "stages": stages,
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
                "cases": len(suite.cases),
                "failures": failures,
            },
            "observations",
        )
    )
