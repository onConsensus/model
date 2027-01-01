"""Read-only assessment and comparisons of existing artifacts."""

from __future__ import annotations

import re
from decimal import Decimal
from fractions import Fraction
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import Outcome
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.manifest.manifest import verify_manifest
from oc.manifest.provenance import readiness
from oc.manifest.records import parse_record
from oc.manifest.replay import replay_plan

_MISSING = object()


def dossier(manifest: Any, environment: Any = None) -> dict[str, Any]:
    manifest = verify_manifest(manifest)
    plan = replay_plan(manifest, environment)
    body = {
        "schema_version": "1.0",
        "manifest": manifest,
        "replay": plan,
        "readiness": readiness(plan["findings"] + manifest["findings"]),
    }
    result = body | {"dossier_digest": digest_object("manifest.dossier", body)}
    validate(result, "v1/manifest/dossier.schema.json")
    return result


def _select(value: Any, pointer: str) -> Any:
    for part in pointer.split("/")[1:]:
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]{0,8}", key):
            index = int(key)
            if index >= len(value):
                return _MISSING
            value = value[index]
        else:
            return _MISSING
    return value


def _number(value: Any) -> Fraction | None:
    if type(value) is int and value.bit_length() <= 1024:
        return Fraction(value)
    if isinstance(value, Decimal):
        rep = value.as_tuple()
        if isinstance(rep.exponent, int) and abs(rep.exponent) <= 1024 and len(rep.digits) <= 1024:
            return Fraction(value)
    return None


def _compare(left: Any, right: Any, tolerance: str | None) -> Outcome:
    if (
        left is _MISSING
        or right is _MISSING
        or isinstance(left, (list, dict))
        or isinstance(right, (list, dict))
    ):
        return Outcome.UNKNOWN
    if tolerance is None:
        numeric = type(left) in (int, Decimal) and type(right) in (int, Decimal)
        same = (type(left) is type(right) or numeric) and left == right
        return Outcome.PASS if same else Outcome.FAIL
    before, after = _number(left), _number(right)
    if before is None or after is None:
        return Outcome.UNKNOWN
    return Outcome.PASS if abs(before - after) <= Fraction(tolerance) else Outcome.FAIL


def compare_artifacts(manifest: Any, archived: bytes, candidate: bytes) -> dict[str, Any]:
    """Bind the baseline to the manifest. Use only its preregistered scalar checks."""
    verified = verify_manifest(manifest)
    baseline, observed = digest_bytes(archived), digest_bytes(candidate)
    expected = verified["observation"]["digest"]
    binding = (
        Outcome.UNKNOWN
        if expected is None
        else (Outcome.PASS if baseline == expected else Outcome.FAIL)
    )
    exact = (
        Outcome.UNKNOWN
        if binding is not Outcome.PASS
        else (Outcome.PASS if baseline == observed else Outcome.FAIL)
    )
    criteria = verified.get("provenance", {}).get("semantic_checks", [])
    checks = []
    if binding is Outcome.PASS and verified["verdict"] == Outcome.PASS and criteria:
        try:
            a = parse_record(archived, "archived result")
            b = parse_record(candidate, "candidate result")
        except OcError:
            a = b = _MISSING
        for rule in criteria:
            pointer = rule["pointer"]
            outcome = _compare(_select(a, pointer), _select(b, pointer), rule["absolute_tolerance"])
            checks.append({"pointer": pointer, "outcome": outcome.value})
    statuses = {check["outcome"] for check in checks}
    semantic = (
        Outcome.FAIL
        if Outcome.FAIL in statuses
        else (Outcome.PASS if statuses == {Outcome.PASS} else Outcome.UNKNOWN)
    )
    body = {
        "schema_version": "1.0",
        "manifest_digest": verified["manifest_digest"],
        "archive_digest": baseline,
        "candidate_digest": observed,
        "archive_binding": binding.value,
        "exact_bytes": exact.value,
        "semantic": semantic.value,
        "checks": checks,
    }
    report = body | {"comparison_digest": digest_object("manifest.comparison", body)}
    validate(report, "v1/manifest/comparison.schema.json")
    return report
