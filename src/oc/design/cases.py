"""Planned cases: expansion of a grid into stable identifiers, and accounting."""

from __future__ import annotations

import itertools
import math
import operator
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_object
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.design.reasons import DesignReason as R
from oc.manifest.findings import Finding, Findings
from oc.manifest.runs import Ledger as RecordedLedger

CASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
MAX_CASES = 1_000_000
PLAN = "v1/design/plan.schema.json"
LEDGER = "v1/design/case_ledger.schema.json"
ACCOUNTING = "v1/design/accounting.schema.json"

_FIELD = re.compile(r"\{([A-Za-z][A-Za-z0-9_-]*)\}")
_RELATIONS = {
    "lt": operator.lt,
    "le": operator.le,
    "gt": operator.gt,
    "ge": operator.ge,
    "eq": operator.eq,
    "ne": operator.ne,
}
# An output exists for these. A zero response or an undecided case is a result.
WITH_OUTPUT = ("completed", "censored", "zero_response", "inconclusive")


def load_plan(data: Any) -> dict[str, Any]:
    validate(data, PLAN)
    return dict(data)


def plan_digest(plan: Mapping[str, Any]) -> str:
    return digest_object("design.plan", dict(plan))


def _levels(factor: Mapping[str, Any]) -> Sequence[str | int]:
    listed, span = factor["levels"], factor["range"]
    if (listed is None) == (span is None):
        raise OcError(R.DESIGN_GRID_INVALID, "give levels or a range", where=factor["name"])
    if listed is not None:
        return list(listed)
    levels = range(span["from"], span["to"] + 1, span["step"])
    if not levels:
        raise OcError(R.DESIGN_GRID_INVALID, "the range is empty", where=factor["name"])
    return levels


def _allowed(constraint: Mapping[str, Any], values: Mapping[str, str | int]) -> bool:
    name, other = constraint["factor"], constraint["other"]
    if name not in values:
        raise OcError(R.DESIGN_GRID_INVALID, "a constraint names an unknown factor", where=name)
    left, right = values[name], values.get(other, other) if isinstance(other, str) else other
    if type(left) is not type(right):
        raise OcError(R.DESIGN_GRID_INVALID, "a constraint compares text and number", where=name)
    return bool(_RELATIONS[constraint["relation"]](left, right))


def expand(grid: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every combination the constraints allow, in the order of the factors."""
    factors = grid["factors"]
    names = [factor["name"] for factor in factors]
    if len(set(names)) != len(names):
        raise OcError(R.DESIGN_GRID_INVALID, "a factor is repeated")
    digits = {factor["name"]: factor["digits"] for factor in factors}
    levels = [_levels(factor) for factor in factors]
    if math.prod(len(found) for found in levels) > MAX_CASES:
        raise OcError(R.DESIGN_GRID_INVALID, f"more than {MAX_CASES} combinations")

    def fill(template: str, values: Mapping[str, str | int]) -> str:
        def level(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in values:
                raise OcError(R.DESIGN_GRID_INVALID, "a template names an unknown factor")
            value = values[name]
            return f"{value:0{digits[name]}d}" if isinstance(value, int) else value

        text = _FIELD.sub(level, template)
        if not CASE_ID.fullmatch(text):
            raise OcError(R.DESIGN_GRID_INVALID, "a template does not give a case identifier")
        return text

    cases = []
    for combination in itertools.product(*levels):
        values = dict(zip(names, combination, strict=True))
        if not all(_allowed(constraint, values) for constraint in grid["constraints"]):
            continue
        cases.append(
            {
                "case_id": fill(grid["case_id"], values),
                "pair_id": fill(grid["pair_id"], values) if grid["pair_id"] else None,
                "split": grid["split"],
                "negative_control": grid["negative_control"],
                "params": values,
            }
        )
    return cases


def planned_cases(
    grids: Iterable[Mapping[str, Any]], listed: Iterable[dict[str, Any]], planned: int
) -> list[dict[str, Any]]:
    """All cases of a plan, or a refusal if they are not the ones it counts."""
    cases = [case for grid in grids for case in expand(grid)] + list(listed)
    repeated = [name for name, n in Counter(c["case_id"] for c in cases).items() if n > 1]
    if repeated:
        raise OcError(R.DESIGN_CASE_DUPLICATE, "two planned cases share a name", where=repeated[0])
    if len(cases) != planned:
        raise OcError(
            R.DESIGN_CASE_COUNT_MISMATCH, f"the design gives {len(cases)} cases, not {planned}"
        )
    home: dict[str, str] = {}
    for case in cases:
        pair = case["pair_id"]
        if pair is not None and home.setdefault(pair, case["split"]) != case["split"]:
            raise OcError(R.DESIGN_SPLIT_LEAK, "a pair spans two splits", where=pair)
    return cases


def case_ledger(plan: Mapping[str, Any]) -> dict[str, Any]:
    """The frozen list of cases. Its digest changes if any case does."""
    found = plan["cases"]
    cases = planned_cases(found["grids"], found["listed"], found["planned_cases"])
    body = {
        "schema_version": "1.0",
        "study": plan["study"],
        "plan_version": plan["version"],
        "plan_digest": plan_digest(plan),
        "count": len(cases),
        "splits": dict(Counter(case["split"] for case in cases)),
        "negative_controls": sum(case["negative_control"] for case in cases),
        "cases": cases,
    }
    ledger = body | {"ledger_digest": digest_object("design.case_ledger", body)}
    validate(ledger, LEDGER)
    return ledger


def check_ledger(ledger: Any) -> dict[str, Any]:
    validate(ledger, LEDGER)
    body = {key: value for key, value in ledger.items() if key != "ledger_digest"}
    if digest_object("design.case_ledger", body) != ledger["ledger_digest"]:
        raise OcError(R.DESIGN_LEDGER_MISMATCH, "the ledger changed after it was frozen")
    names = {case["case_id"] for case in ledger["cases"]}
    if len(names) != len(ledger["cases"]):
        raise OcError(R.DESIGN_CASE_DUPLICATE, "the ledger repeats a planned case ID")
    return dict(ledger)


def recorded_outcomes(ledger: RecordedLedger) -> list[dict[str, Any]]:
    """Rows of a website case ledger as outcomes."""
    found = []
    for index, row in enumerate(ledger.rows):
        attempt = row.get("attempt")
        if type(attempt) is not int or attempt < 1:
            raise OcError(
                R.DESIGN_OUTCOME_INVALID,
                "a recorded outcome needs a positive integer attempt",
                where=f"/rows/{index}/attempt",
            )
        found.append(
            {
                "case_id": row["case_id"],
                "attempt": attempt,
                "state": row["status"],
                "reason": str(row["failure"].get("kind")) if row.get("failure") else None,
            }
        )
    return found


def account(
    ledger: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    problems: Iterable[Finding] = (),
) -> dict[str, Any]:
    """Settle every planned case. The last attempt decides; earlier ones stay visible.

    `problems` are findings from reading the outcomes, such as a cut-off file.
    """
    findings = Findings(list(problems))
    ledger = check_ledger(ledger)
    validate({"schema_version": "1.0", "rows": list(rows)}, "v1/design/outcomes.schema.json")
    planned = [case["case_id"] for case in ledger["cases"]]
    known = set(planned)
    attempts: dict[str, dict[int, Mapping[str, Any]]] = {}
    duplicates: set[str] = set()
    for row in rows:
        seen = attempts.setdefault(row["case_id"], {})
        if row["attempt"] in seen:
            duplicates.add(row["case_id"])
        seen[row["attempt"]] = row
    for name, seen in attempts.items():
        # A second output for one case would let someone choose between them.
        if sum(row["state"] in WITH_OUTPUT for row in seen.values()) > 1:
            duplicates.add(name)
    final = {name: seen[max(seen)] for name, seen in attempts.items() if name in known}
    unrecorded = [name for name in planned if name not in final]
    unplanned = sorted(set(attempts) - known)
    retried = sorted(name for name in final if len(attempts[name]) > 1)
    counts = Counter(row["state"] for row in final.values())
    if unrecorded:
        counts["unrecorded"] = len(unrecorded)

    for name in unrecorded:
        findings.fail("cases-complete", R.DESIGN_CASE_MISSING, name)
    for name, row in sorted(final.items()):
        state = row["state"]
        if state == "missing":
            findings.fail("cases-complete", R.DESIGN_CASE_MISSING, name)
        elif state == "skipped":
            findings.fail("cases-complete", R.DESIGN_CASE_SKIPPED, name)
        elif state == "failed":
            findings.fail("cases-complete", R.DESIGN_CASE_FAILED, name)
        elif state == "inconclusive":
            findings.unknown("case-outcome", R.DESIGN_CASE_INCONCLUSIVE, name, required=False)
        if state in ("skipped", "failed", "missing") and not row["reason"]:
            findings.fail("case-reasons", R.DESIGN_REASON_MISSING, name)
    for name in unplanned:
        findings.fail("cases-planned", R.DESIGN_CASE_UNPLANNED, name)
    for name in sorted(duplicates):
        findings.fail("cases-unique", R.DESIGN_CASE_DUPLICATE, name)
    for name in retried:
        findings.unknown("case-attempts", R.DESIGN_CASE_RETRIED, name, required=False)
    for check in ("cases-complete", "cases-planned", "cases-unique", "case-reasons"):
        findings.settle(check)
    with_output = sum(counts[state] for state in WITH_OUTPUT)
    body = {
        "schema_version": "1.0",
        "study": ledger["study"],
        "ledger_digest": ledger["ledger_digest"],
        "planned": len(planned),
        "counts": dict(sorted(counts.items())),
        "unrecorded": unrecorded,
        "unplanned": unplanned,
        "duplicates": sorted(duplicates),
        "retried": retried,
        "sweep_complete": with_output == len(planned) and findings.verdict.value == "PASS",
        "denominators": {
            "planned": len(planned),
            "attempted": len(planned) - len(unrecorded) - counts["skipped"] - counts["missing"],
            "with_output": with_output,
        },
        "findings": findings.to_list(),
        "verdict": findings.verdict.value,
    }
    if len(rows) != len(final):
        body["attempt_counts"] = dict(sorted(Counter(row["state"] for row in rows).items()))
    report = body | {"accounting_digest": digest_object("design.accounting", body)}
    validate(report, ACCOUNTING)
    return report
