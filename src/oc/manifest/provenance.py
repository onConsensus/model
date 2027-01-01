"""Audit explicitly registered replay controls against supplied evidence."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from oc.core.contracts import Outcome
from oc.core.errors import OcError
from oc.core.paths import safe_relpath
from oc.core.schema import validate
from oc.manifest.findings import Findings
from oc.manifest.package import Package
from oc.manifest.reasons import ManifestReason as R
from oc.manifest.records import HEX40
from oc.manifest.runs import CASE_ID, Ledger

PROVENANCE = "v1/manifest/provenance.schema.json"
POLICY = "v1/manifest/replay_controls.schema.json"
_CONDITIONS = {"os", "architecture", "locale", "timezone", "cpu_count", "memory_bytes"}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}")
_SEED = re.compile(r"(?:0|[1-9][0-9]{0,77})")


def _check(f: Findings, name: str, subject: str, observed: Any, expected: Any) -> None:
    if observed is None or expected is None:
        f.unknown(name, R.MANIFEST_PROVENANCE_MISSING, subject)
    elif type(observed) is not type(expected) or observed != expected:
        f.fail(name, R.MANIFEST_PROVENANCE_MISMATCH, subject)
    else:
        f.ok(name, subject)


def _policy(protocol: Mapping[str, Any], f: Findings) -> Mapping[str, Any]:
    value = protocol.get("reproducibility")
    if value is None:
        f.unknown("registered-controls", R.MANIFEST_PROVENANCE_MISSING, "reproducibility")
        return {}
    if not isinstance(value, dict):
        f.fail("registered-controls", R.MANIFEST_RECORD_INVALID, "reproducibility")
        return {}
    try:
        validate(value, POLICY)
        for path in value["lockfiles"]:
            safe_relpath(path)
        keys = [item["pointer"] for item in value["semantic_checks"]]
        if len(set(keys)) != len(keys):
            raise OcError(R.MANIFEST_RECORD_INVALID, "duplicate comparison pointer")
        if value["seed_policy"]["kind"] == "none" and (
            value["seed_policy"]["commit"] is not None or value["seed_policy"]["reuse"] != "unique"
        ):
            raise OcError(R.MANIFEST_RECORD_INVALID, "a seedless policy carries seed settings")
    except OcError:
        f.fail("registered-controls", R.MANIFEST_RECORD_INVALID, "reproducibility")
        return {}
    f.ok("registered-controls", "reproducibility")
    return value


def _case_coverage(
    policy: Mapping[str, Any],
    planned: int | None,
    ledger: Ledger | None,
    ledgers_bound: bool,
    f: Findings,
) -> dict[str, Any]:
    expected = policy.get("expected_cases")
    have = {row["case_id"] for row in ledger.rows} if ledger else set()
    want = set(expected or ())
    missing = sorted(want - have)
    unexpected = sorted(have - want) if expected is not None else []
    if expected is None or planned is None or ledger is None:
        f.unknown("case-coverage", R.MANIFEST_PROVENANCE_MISSING, "expected cases and ledger")
    elif not ledgers_bound or len(want) != planned or missing or unexpected:
        f.fail("case-coverage", R.MANIFEST_LEDGER_INCOMPLETE, "case identities")
    else:
        f.ok("case-coverage", "case identities")
    if ledger is None:
        f.unknown("case-outcomes", R.MANIFEST_PROVENANCE_MISSING, "case ledger")
    elif ledger.counts["failed"] or ledger.counts["missing"]:
        f.fail("case-outcomes", R.MANIFEST_LEDGER_INCOMPLETE, "failed or missing cases")
    elif ledger.counts["censored"] and policy.get("allow_censored") is not True:
        f.unknown("case-outcomes", R.MANIFEST_CASE_INCONCLUSIVE, "censored cases")
    else:
        f.ok("case-outcomes", "recorded ledger outcomes")
    return {
        "expected": len(want) if expected is not None else None,
        "seen": len(have),
        "missing": missing,
        "unexpected": unexpected,
    }


def _seed_policy(
    policy: Mapping[str, Any],
    ledger: Ledger | None,
    result: Mapping[str, Any],
    bound: bool,
    f: Findings,
) -> None:
    rule = policy.get("seed_policy")
    if rule is None or ledger is None or not bound:
        f.unknown("seed-policy", R.MANIFEST_SEED_MISSING, "bound seed ledger and registered policy")
        return
    kind = rule["kind"]
    if policy["workflow"] == "stochastic" and kind == "none":
        f.fail("seed-policy", R.MANIFEST_SEED_INVALID, "stochastic workflow without seed policy")
        return
    used = [row for row in ledger.rows if row["status"] in ("completed", "censored")]
    if not used:
        f.unknown("seed-policy", R.MANIFEST_SEED_MISSING, "no observed cases")
        return
    if kind == "none":
        if result.get("seed_commit") is not None or any(
            row.get("seed") is not None for row in used
        ):
            f.fail("seed-policy", R.MANIFEST_SEED_INVALID, "unexpected seed")
        else:
            f.ok("seed-policy", "seedless")
        return
    commitment = result.get("seed_commit")
    if commitment is None or rule["commit"] is None:
        f.unknown("seed-policy", R.MANIFEST_SEED_MISSING, "seed_commit")
    elif (
        not isinstance(commitment, str)
        or not HEX40.fullmatch(commitment)
        or commitment != rule["commit"]
    ):
        f.fail("seed-policy", R.MANIFEST_SEED_INVALID, "seed_commit")
    groups: dict[str, set[str]] = {}
    owners: dict[str, set[str]] = {}
    invalid = 0
    for row in used:
        seed, case = row.get("seed"), row["case_id"]
        if type(seed) not in (str, int) or _SEED.fullmatch(str(seed)) is None:
            invalid += 1
            continue
        group = row.get("pair_id") if rule["reuse"] == "within_pair" else case
        if not isinstance(group, str) or CASE_ID.fullmatch(group) is None:
            invalid += 1
            continue
        groups.setdefault(group, set()).add(str(seed))
        owners.setdefault(str(seed), set()).add(group)
    if invalid:
        f.fail(
            "seed-policy", R.MANIFEST_SEED_INVALID, f"{invalid} cases with invalid seed metadata"
        )
    if any(len(values) != 1 for values in (*groups.values(), *owners.values())):
        f.fail("seed-policy", R.MANIFEST_SEED_INVALID, "seed reuse")
    f.settle("seed-policy")


def _metadata(receipt: Mapping[str, Any], name: str, f: Findings) -> Mapping[str, Any]:
    value = receipt.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        f.fail(name, R.MANIFEST_RECORD_INVALID, name)
        return {}
    return value


def audit_provenance(
    package: Package,
    protocol: Mapping[str, Any],
    result: Mapping[str, Any],
    ledger: Ledger | None,
    ledger_bound: bool,
    findings: Findings,
) -> dict[str, Any]:
    policy = _policy(protocol, findings)
    receipt = package.receipt
    compilers = _metadata(receipt, "compilers", findings)
    observed_compilers = {
        name: value
        for name, value in compilers.items()
        if _NAME.fullmatch(name) and isinstance(value, str) and _VERSION.fullmatch(value)
    }
    if len(compilers) != len(observed_compilers):
        findings.fail("compilers", R.MANIFEST_RECORD_INVALID, "compiler identity")
    expected_compilers = policy.get("compilers")
    if expected_compilers is None:
        findings.unknown("compilers", R.MANIFEST_PROVENANCE_MISSING, "registered compiler versions")
    else:
        for name, expected in sorted(expected_compilers.items()):
            _check(findings, "compilers", name, observed_compilers.get(name), expected)
        findings.settle("compilers")
    recorded = _metadata(receipt, "operating_conditions", findings)
    observed = {}
    for name in sorted(_CONDITIONS & recorded.keys()):
        value = recorded[name]
        if (
            type(value) is int and 0 < value <= 2**53 - 1
            if name in ("cpu_count", "memory_bytes")
            else isinstance(value, str) and 0 < len(value) <= 128 and value.isprintable()
        ):
            observed[name] = value
        else:
            findings.fail("operating-conditions", R.MANIFEST_RECORD_INVALID, name)
    for name in sorted(_CONDITIONS):
        _check(
            findings,
            "operating-conditions",
            name,
            observed.get(name),
            policy.get("operating_conditions", {}).get(name),
        )
    locks = {}
    if policy.get("lockfiles") is None:
        findings.unknown("lockfiles", R.MANIFEST_PROVENANCE_MISSING, "registered lockfiles")
    else:
        for path, digest in sorted(policy["lockfiles"].items()):
            item = package.files.get(f"inputs/{path}")
            locks[path] = item.digest if item else None
            _check(findings, "lockfiles", path, locks[path], digest)
        findings.settle("lockfiles")
    coverage = _case_coverage(
        policy,
        (protocol.get("inclusion") or {}).get("planned_cases"),
        ledger,
        ledger_bound,
        findings,
    )
    _seed_policy(policy, ledger, result, ledger_bound, findings)
    image = receipt.get("runner_image")
    pinned = policy.get("runner_image_digest")
    image_sha = image.get("sha256") if isinstance(image, dict) else None
    actual = f"sha256:{image_sha}" if isinstance(image_sha, str) else None
    _check(findings, "image-binding", "runner image digest", actual, pinned)
    document = {
        "workflow": policy.get("workflow"),
        "seed_policy": policy.get("seed_policy"),
        "compilers": observed_compilers,
        "operating_conditions": observed,
        "lockfiles": locks,
        "coverage": coverage,
        "semantic_checks": policy.get("semantic_checks", []),
    }
    validate(document, PROVENANCE)
    return document


def readiness(findings: list[dict[str, Any]]) -> dict[str, Any]:
    """One vote per required check. A missing or failed subcheck blocks that control."""
    grouped: dict[str, set[Outcome]] = {}
    for item in findings:
        if item["required"]:
            grouped.setdefault(item["check"], set()).add(Outcome(item["outcome"]))
    rows = [
        {
            "control": control,
            "outcome": (
                Outcome.FAIL
                if Outcome.FAIL in outcomes
                else Outcome.UNKNOWN
                if Outcome.UNKNOWN in outcomes
                else Outcome.PASS
            ).value,
        }
        for control, outcomes in sorted(grouped.items())
    ]
    completed = sum(row["outcome"] == Outcome.PASS for row in rows)
    return {
        "completed": completed,
        "total": len(rows),
        "score_basis_points": (10_000 * completed // len(rows)) if rows else None,
        "controls": rows,
    }
