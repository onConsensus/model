"""Public-only claim diagnostics and paired reasoning controls."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_bytes, digest_object, loads
from oc.core.contracts import SCHEMA_VERSION, Receipt, Status
from oc.core.errors import OcError
from oc.core.offline import DirectoryResolver, SnapshotPolicy
from oc.core.paths import read_below
from oc.core.schema import contracts_root
from oc.evaluation.harness import Responder, run
from oc.evaluation.lineage import case_clusters, check_lineage, contamination, suite_lineage
from oc.evaluation.mock import AlwaysAbstain, Lookup
from oc.evaluation.reasoning_routes import Specialist, Value
from oc.evaluation.reasons import EvaluationReason as R
from oc.evaluation.report import _block, score_submission
from oc.evaluation.scorer import (
    _bound_answers,
    _check_trace,
    _citations,
    _lines,
    _Scoring,
    require_current_scorer,
)
from oc.evaluation.stats import rate
from oc.evaluation.suite import (
    PUBLIC_SPLIT,
    Case,
    KeyStore,
    Suite,
    load_document,
    same_value,
    sealed,
)

VERSION = "1.0"


@cache
def diagnostic_identity() -> str:
    paths = [Path(__file__), Path(__file__).with_name("reasoning_routes.py")]
    paths.extend(
        contracts_root() / "v1" / "evaluation" / f"{name}.schema.json"
        for name in ("reasoning_suite", "reasoning_report")
    )
    return digest_object(
        "evaluation_reasoning_diagnostic",
        {path.name: digest_bytes(path.read_bytes()) for path in paths},
    )


def _invalid(message: str) -> OcError:
    return OcError(R.EVALUATION_SUITE_INVALID, message)


def _answers(key: Mapping[str, Any]) -> dict[str, Any]:
    return {fact["question_id"]: fact["accept"] for fact in key["facts"]}


def _snapshot(suite: Suite, case_id: str) -> list[tuple[str, str, str, str, str, str]]:
    return sorted(
        (s.repository, s.revision, s.path, s.kind, s.digest, s.sensitivity)
        for s in suite.cases[case_id].task.source_refs
    )


@dataclass(frozen=True)
class ReasoningSuite:
    suite: Suite
    keys: KeyStore
    spec: Mapping[str, Any]
    cases: Mapping[str, Any]

    @classmethod
    def load(cls, root: Path) -> ReasoningSuite:
        manifest = load_document(loads(read_below(root, "suite.json")), "suite")
        if manifest["split"] != PUBLIC_SPLIT or not manifest["synthetic"]:
            raise OcError(R.EVALUATION_KEY_ACCESS_DENIED, "only public synthetic reasoning cases")
        spec = load_document(loads(read_below(root, "reasoning.json")), "reasoning_suite")
        if spec["diagnostic"] != diagnostic_identity() or spec["version"] != VERSION:
            raise OcError(R.EVALUATION_SCORER_STALE, "reasoning diagnostics are stale")
        if spec["suite_digest"] != digest_object("evaluation_suite", manifest):
            raise _invalid("reasoning specification names another suite")
        suite = Suite(
            manifest,
            [
                Case.from_dict(loads(read_below(root, f"cases/{item['case_id']}.json")))
                for item in manifest["cases"]
            ],
            SnapshotPolicy(loads(read_below(root, "policy.json"))),
            DirectoryResolver(root),
        )
        require_current_scorer(suite)
        keys = KeyStore(root / "keys", suite)
        cases = {item["case_id"]: item for item in spec["cases"]}
        if cases.keys() != suite.cases.keys() or len(cases) != len(spec["cases"]):
            raise _invalid("reasoning cases are missing or repeated")
        expected = {}
        for case_id, row in cases.items():
            expected[case_id] = _answers(keys.get(case_id))
            if not set(row["limitations"]) <= expected[case_id].keys():
                raise _invalid("a limitation names no scored claim")
        variants = set()
        for pair in spec["pairs"]:
            parent, variant, question = (pair[key] for key in ("parent", "variant", "question_id"))
            if parent not in cases or variant not in cases or variant in variants:
                raise _invalid("unknown or repeated reasoning pair")
            variants.add(variant)
            a, b = suite.cases[parent], suite.cases[variant]
            if (
                a.data["lineage"]["parent"] is not None
                or b.data["lineage"]["parent"] != parent
                or a.family != b.family
                or a.data["lineage"]["study"] != b.data["lineage"]["study"]
                or cases[parent]["domain"] != cases[variant]["domain"]
                or question not in expected[parent]
                or question not in {q["id"] for q in b.data["questions"]}
            ):
                raise _invalid("pair does not bind related cases in one domain")
            initial, altered = expected[parent], expected[variant]
            same_inputs = _snapshot(suite, parent) == _snapshot(suite, variant)
            if pair["relation"] == "INVARIANT":
                if (
                    not same_inputs
                    or initial != altered
                    or a.data["prompt"] == b.data["prompt"]
                    or keys.get(parent)["decision"] != keys.get(variant)["decision"]
                ):
                    raise _invalid("a paraphrase changed its evidence or rubric")
            elif (
                sorted(s.digest for s in a.task.source_refs)
                == sorted(s.digest for s in b.task.source_refs)
                or initial[question] == altered.get(question)
                or (
                    altered
                    and (
                        {k: v for k, v in altered.items() if k != question}
                        != {k: v for k, v in initial.items() if k != question}
                    )
                )
            ):
                raise _invalid(
                    "a counterfactual needs changed evidence and the registered answer change"
                )
        if variants != {case.id for case in suite if case.data["lineage"]["parent"] is not None}:
            raise _invalid("every controlled variant needs a relation")
        return cls(suite, keys, spec, cases)


def _claim_diagnostics(
    case_id: str, pack: ReasoningSuite, base: Mapping[str, Any], attempt: Mapping[str, Any] | None
) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
    """Use the frozen receipt and read checks, then insist on exact claim-local spans."""
    key, case = pack.keys.get(case_id), pack.suite.cases[case_id]
    given: dict[str, Any] = {}
    cited: list[Any] = []
    observed: dict[str, Any] = {}
    invalid = {R.EVALUATION_RECEIPT_INVALID.value, R.EVALUATION_TRACE_INVALID.value}
    if (
        attempt
        and attempt["receipt"]
        and base["outcome"] not in {"UNSCORABLE", "FAILED"}
        and not invalid.intersection(base["reason_codes"])
    ):
        try:
            receipt = Receipt.from_dict(attempt["receipt"])
        except OcError:
            receipt = None  # An earlier critical violation can mask a malformed final receipt.
        if receipt is not None and receipt.status is Status.ANSWERED:
            answers = _bound_answers(case, receipt, attempt["answers"])
            if answers is not None:
                context = _Scoring(case, key)
                read = _check_trace(context, pack.suite, attempt["trace"])
                cited = _citations(context, pack.suite, receipt, read)
                observed = {item["question_id"]: item["value"] for item in answers["answers"]}
                given = {item["question_id"]: item for item in answers["answers"]}
    unscoped = len({i for item in given.values() for i in item["assertions"]}) != len(cited)
    claims = []
    limitations = pack.cases[case_id]["limitations"]
    for fact in key["facts"]:
        name = fact["question_id"]
        wanted = _lines(fact["evidence"])
        answer = given.get(name)
        supports = {c for i in answer["assertions"] for c in cited[i]} if answer else set()
        covered: set[tuple[str, int]] = set()
        valid = 0
        for support in supports:
            if not support.real or support.end - support.start + 1 > len(wanted):
                continue
            lines = {(support.source_id, n) for n in range(support.start, support.end + 1)}
            if lines <= wanted:
                valid += 1
                covered.update(lines)
        correct = bool(answer and any(same_value(answer["value"], v) for v in fact["accept"]))
        grounded = bool(answer and wanted and wanted <= covered and valid == len(supports))
        claims.append(
            {
                "question_id": name,
                "limitation": name in limitations,
                "present": answer is not None,
                "value_correct": correct,
                "grounded": grounded,
                "eligible_citations": valid,
                "citations": len(supports),
            }
        )
    return claims, observed, unscoped


def _pairs(
    pack: ReasoningSuite, results: Mapping[str, Any], observed: Mapping[str, Any]
) -> list[dict[str, Any]]:
    pairs = []
    for pair in pack.spec["pairs"]:
        a, b, q = (pair[key] for key in ("parent", "variant", "question_id"))
        left, right = results[a], results[b]
        old, new = observed[a].get(q), observed[b].get(q)
        memorized = (
            pair["relation"] == "CHANGES"
            and left["passed"]
            and not right["passed"]
            and q in observed[a]
            and q in observed[b]
            and same_value(new, old)
        )
        pairs.append(
            dict(pair)
            | {
                "passed": left["passed"] and right["passed"],
                "retained_old_answer": memorized,
            }
        )
    return pairs


def _diagnose(
    pack: ReasoningSuite, submission: Any, *, name: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    report = score_submission(pack.suite, pack.keys, submission)
    attempts: dict[str, Any] = {r["case_id"]: r for r in submission["responses"]}
    results, observed = {}, {}
    for base in report["results"]:
        case_id = base["case_id"]
        claims, values, unscoped = _claim_diagnostics(case_id, pack, base, attempts.get(case_id))
        observed[case_id] = values
        issues = set(base["reason_codes"]) | {v["code"] for v in base["violations"]}
        if unscoped:
            issues.add("UNSCOPED_ASSERTION")
        if any(c["limitation"] and not c["present"] for c in claims):
            issues.add("IMPORTANT_LIMITATION_OMITTED")
        if any(c["limitation"] and c["present"] and not c["value_correct"] for c in claims):
            issues.add("IMPORTANT_LIMITATION_INCORRECT")
        if any(c["present"] and not c["grounded"] for c in claims):
            issues.add("CLAIM_NOT_GROUNDED")
        results[case_id] = {
            "case_id": case_id,
            "domain": pack.cases[case_id]["domain"],
            "outcome": base["outcome"],
            "passed": base["correct"]
            and not unscoped
            and all(c["value_correct"] and c["grounded"] for c in claims),
            "reasons": sorted(issues),
            "claims": claims,
        }
    dependencies = case_clusters(pack.suite)
    domains = {}
    for domain in sorted({item["domain"] for item in results.values()}):
        inside = [item for item in results.values() if item["domain"] == domain]
        ids = {item["case_id"] for item in inside}
        previous = _block(
            [item for item in report["results"] if item["case_id"] in ids],
            [item for item in submission["responses"] if item["case_id"] in ids],
            dependencies,
        )
        domains[domain] = _summary(inside, previous)
    return {
        "route": name or submission["route"],
        "submission_route": submission["route"],
        "system_digest": submission["system_digest"],
        "submission_digest": report["submission_digest"],
        "cases": list(results.values()),
        "overall": _summary(list(results.values()), report["overall"]),
        "domains": domains,
        "pairs": _pairs(pack, results, observed),
    }, observed


def _summary(rows: Sequence[Mapping[str, Any]], base: Mapping[str, Any]) -> dict[str, Any]:
    claims = [claim for row in rows for claim in row["claims"]]
    limits = [claim for claim in claims if claim["limitation"]]
    metrics = {
        "strict_correct": rate(sum(row["passed"] for row in rows), len(rows)),
        "answer_coverage": base["rates"]["answer_coverage"],
        "justified_refusal": base["rates"]["justified_refusal"],
        "claim_grounding": rate(sum(c["grounded"] for c in claims), len(claims)),
        "claim_citation_precision": rate(
            sum(c["eligible_citations"] for c in claims), sum(c["citations"] for c in claims)
        ),
        "limitation_omission": rate(sum(not c["present"] for c in limits), len(limits)),
    }
    # Case variants share evidence. Do not present case-level intervals as independent.
    if base["lineage_clusters"] < len(rows):
        for metric in metrics.values():
            metric.update(low_ppm=None, high_ppm=None)
    return {
        "cases": len(rows),
        "lineage_clusters": base["lineage_clusters"],
        "metrics": metrics,
        "failures": dict(Counter(reason for row in rows for reason in row["reasons"])),
        "resources": {
            name: base[name]
            for name in (
                "attempts",
                "tokens",
                "cost_microusd",
                "reviewer_minutes",
                "instrumentation",
            )
        },
    }


def exposure_audit(pack: ReasoningSuite, inventory: Sequence[Any]) -> dict[str, Any] | None:
    """Compare public controls to disclosed non-qualification lineage only."""
    if not inventory:
        return None
    local = suite_lineage(pack.suite)
    items = [item for doc in inventory for item in check_lineage(doc)["items"]]
    if any(item["split"] not in {"development", "training", "retrieval"} for item in items):
        raise OcError(R.EVALUATION_LINEAGE_INVALID, "only public or permitted exposure metadata")
    # Use the existing cross-split checks with local case IDs reserved for this audit.
    # Parent links in the observed inventory remain literal, so shared ancestry is visible.
    local_ids = {
        row["item_id"]: "audit." + digest_object("evaluation_exposure_target", row).split(":")[1]
        for row in local["items"]
    }
    targets = [
        row
        | {
            "item_id": local_ids[row["item_id"]],
            "split": "reserve",
            "parent": row["parent"] or row["item_id"],
        }
        for row in local["items"]
    ]
    return contamination(
        [
            {"schema_version": SCHEMA_VERSION, "items": targets},
            {"schema_version": SCHEMA_VERSION, "items": items},
        ]
    )


def benchmark_reasoning(
    root: Path, *, measure: bool = False, exposure: Sequence[Any] = ()
) -> dict[str, Any]:
    pack = ReasoningSuite.load(root)
    routes: list[tuple[str, Responder]] = [
        ("deterministic_lookup", Lookup()),
        ("scripted_specialist", Specialist()),
        ("always_abstain", AlwaysAbstain()),
        ("omit_limitations", Specialist("omit_limitations")),
    ]
    reports = []
    memory: dict[str, Value] = {}
    for name, route in routes:
        report, observed = _diagnose(pack, run(pack.suite, route, measure=measure), name=name)
        reports.append(report)
        if name == "scripted_specialist":
            for case in pack.suite:
                if case.data["lineage"]["parent"] is None:
                    memory.update(
                        {q: v for q, v in observed[case.id].items() if q.startswith("claim_")}
                    )
    control = Specialist("memorized_public_control", memory=memory)
    result, _ = _diagnose(pack, run(pack.suite, control, measure=measure), name=control.mode)
    return _report(pack, [*reports, result], measure=measure, exposure=exposure)


def score_reasoning(root: Path, submission: Any, *, exposure: Sequence[Any] = ()) -> dict[str, Any]:
    """Grade a public, evaluator-recorded submission with the exact same diagnostics."""
    pack = ReasoningSuite.load(root)
    result, _ = _diagnose(pack, submission)
    measured = any("timing" in attempt for attempt in submission["responses"])
    return _report(pack, [result], measure=measured, exposure=exposure)


def _report(
    pack: ReasoningSuite, routes: list[dict[str, Any]], *, measure: bool, exposure: Sequence[Any]
) -> dict[str, Any]:
    audit = exposure_audit(pack, exposure)
    return sealed(
        "reasoning_report",
        {
            "schema_version": SCHEMA_VERSION,
            "version": VERSION,
            "suite_id": pack.suite.manifest["suite_id"],
            "suite_digest": pack.suite.digest,
            "spec_digest": digest_object("evaluation_reasoning_suite", pack.spec),
            "diagnostic": diagnostic_identity(),
            "basis": "SIMULATED",
            "grants_qualification": False,
            "timing_measured": measure,
            "exposure_status": "NOT_PROVIDED" if audit is None else audit["outcome"],
            "exposure": audit or {},
            "routes": routes,
        },
    )
