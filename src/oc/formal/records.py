"""Read-only adapters for recorded checker output, and one small enumeration.

An adapter reports what a file says. Whatever the file leaves out is `null`
with a reason code. No adapter starts a checker.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from typing import Any

from oc import __version__
from oc.core.canonical import digest_bytes, loads
from oc.core.contracts import SourceRef
from oc.core.errors import OcError, Reason
from oc.formal.reasons import FormalReason as Code
from oc.systems.quorum import intersection, majority, quorums_of_size

MAX_WITNESS = 200
OVERLAP = "Every majority of the first set shares a member with every majority of the second"


def _unreadable(detail: str) -> OcError:
    return OcError(Code.FORMAL_RECORD_UNREADABLE, detail)


def _record(source: SourceRef | None, **fields: Any) -> dict[str, Any]:
    origin = None
    if source is not None:
        origin = {"source_id": source.source_id, "digest": source.digest, "path": source.path}
    return _finish(origin, {"witness": None} | fields)


def _finish(origin: dict[str, Any] | None, fields: dict[str, Any]) -> dict[str, Any]:
    record = {"schema_version": "1.0", "source": origin} | fields
    codes = set()
    if record["checker_version"] is None:
        codes.add(Code.FORMAL_VERSION_UNKNOWN)
    if record["property"] is None:
        codes.add(Code.FORMAL_PROPERTY_UNKNOWN)
    if not record["bounds"] and record["kind"] != "PROOF_CHECK":
        codes.add(Code.FORMAL_BOUNDS_UNKNOWN)
    if record["outcome"] == "TIMEOUT":
        codes.add(Code.FORMAL_TIMEOUT_NOT_PROOF)
    if record["outcome"] == "PASSED" and record["cases"] == 0:
        codes.add(Code.FORMAL_VACUOUS_RUN)
    if record["outcome"] == "VIOLATED" and record["witness"] is None:
        codes.add(Code.FORMAL_WITNESS_MISSING)
    return record | {"reason_codes": sorted(code.value for code in codes)}


VERSION = re.compile(r"^TLC2? Version (.{1,200}?)\s*$", re.MULTILINE)
RATE = r"(?: \([^)\n]*\))?"
COUNTS = re.compile(
    rf"([\d,]+) states generated{RATE}, ([\d,]+) distinct states found{RATE}, "
    r"([\d,]+) states left on queue"
)
BROKEN = re.compile(r"^Error: (Invariant|Property|Action property) (\S+) (?:is|was) violated", re.M)
STEP = re.compile(r"^(?:State )?(\d+): <([^>\n]{1,300})>?", re.MULTILINE)


def tlc_log(data: bytes, source: SourceRef, case: str) -> dict[str, Any]:
    """A saved TLC log. It names neither the constants nor a property that held."""
    try:
        text = data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise _unreadable("the log is not UTF-8") from None
    version = VERSION.search(text)
    if version is None:
        raise _unreadable("this is not a TLC log")
    counts = COUNTS.findall(text)
    left = int(counts[-1][2].replace(",", "")) if counts else None
    simulated = "Simulation" in text
    broken = BROKEN.search(text)
    witness = None
    if broken or "Error: Deadlock reached" in text:
        outcome = "VIOLATED"
        steps = [f"{number}: {name}" for number, name in STEP.findall(text)]
        if steps:
            # TLC does not promise the shortest behaviour in every mode.
            witness = {"size": len(steps), "smallest": None, "items": steps[:MAX_WITNESS]}
    elif re.search(r"^Error: Temporal properties were violated", text, re.M):
        outcome = "VIOLATED"
    elif re.search(r"^Error:", text, re.M):
        outcome = "ERROR"
    elif "Model checking completed. No error has been found." in text and left == 0:
        outcome = "PASSED"
    else:
        # The log stops before the checker reports a result.
        outcome = "UNKNOWN"
    return _record(
        source,
        record_id=case,
        kind="MODEL_CHECK",
        checker="TLC",
        checker_version=version[1],
        property=broken[2] if broken else None,
        bounds=[],
        exhaustive=False if simulated or outcome != "PASSED" else True,
        outcome=outcome,
        cases=int(counts[-1][1].replace(",", "")) if counts else None,
        witness=witness,
    )


RESULTS = {
    "success": "PASSED",
    "safety failure": "VIOLATED",
    "liveness failure": "VIOLATED",
    "deadlock failure": "VIOLATED",
    "assumption failure": "ERROR",
    "unknown": "UNKNOWN",
}


def tla_manifest(data: bytes, source: SourceRef, case: str) -> dict[str, Any]:
    """One model of a TLA+ Examples `manifest.json`. `case` is its `.cfg` path.

    The manifest records the expected result. It names no checker version.
    """
    models = [m for module in loads(data)["modules"] for m in module["models"]]
    model = next((m for m in models if m["path"] == case), None)
    if model is None:
        raise _unreadable("the manifest has no such model")
    return _record(
        source,
        record_id=case.rsplit("/", 1)[-1].removesuffix(".cfg").lower(),
        kind="MODEL_CHECK",
        checker="TLC, as listed in the manifest",
        checker_version=None,
        property=None,
        bounds=[],
        exhaustive=model["mode"] == "exhaustive search",
        outcome=RESULTS[model["result"]],
        cases=model.get("distinctStates"),
    )


def quorum_result(data: bytes, source: SourceRef, case: str) -> dict[str, Any]:
    """One policy of the recorded quorum enumeration."""
    result = loads(data)
    row = result["cross_phase_intersection"].get(case)
    if row is None:
        raise _unreadable("the result has no such policy")
    domains = result["failure_domains"]["independent_acceptors"]["acceptors_per_domain"]
    failing = row["disjoint_pairs"]
    if type(failing) is not int or type(row["pairs"]) is not int:
        raise _unreadable("the result does not count its pairs")
    return _record(
        source,
        record_id=f"quorum-{case.replace('_', '-')}",
        kind="ENUMERATION",
        checker=result["experiment"],
        checker_version=None,
        property="Every phase 1 quorum shares a member with every phase 2 quorum",
        bounds=[
            {"name": "acceptors", "value": str(sum(domains))},
            {"name": "phase 1 quorum size", "value": str(row["phase1_size"])},
            {"name": "phase 2 quorum size", "value": str(row["phase2_size"])},
        ],
        exhaustive=result["method"] == "exact_enumeration",
        outcome="VIOLATED" if failing else "PASSED",
        cases=row["pairs"],
    )


def enumerate_majorities(first: Collection[str], second: Collection[str]) -> dict[str, Any]:
    """Compare every majority of one small member set with every one of another."""
    one, two = sorted(set(first)), sorted(set(second))
    if not one or not two or "" in {*one, *two}:
        raise OcError(
            Code.FORMAL_VACUOUS_DOMAIN,
            "a member set must not be empty or have a member without a name",
        )
    result = intersection(quorums_of_size(one, majority(one)), quorums_of_size(two, majority(two)))
    pair = result["witness"]
    return _record(
        None,
        record_id=f"majorities-{len(one)}-{len(two)}",
        kind="ENUMERATION",
        checker="oc.systems.quorum",
        checker_version=__version__,
        property=OVERLAP,
        bounds=[
            {"name": "first members", "value": ", ".join(one)},
            {"name": "second members", "value": ", ".join(two)},
        ],
        exhaustive=True,
        outcome="PASSED" if result["holds"] else "VIOLATED",
        cases=result["pairs"],
        witness=None
        if pair is None
        else {
            "size": len(pair[0]) + len(pair[1]),
            "smallest": True,
            "items": [", ".join(side) for side in pair],
        },
    )


def describe(
    record: Mapping[str, Any], checked: str | None, bounds: list[dict[str, str]]
) -> dict[str, Any]:
    """Add what a person read elsewhere, such as in a model's configuration.

    Only empty fields are filled. The statement that uses the record must cite
    where the additions come from.
    """
    if record["property"] is not None or record["bounds"]:
        raise OcError(
            Code.FORMAL_RECORD_CONFLICT, "the record already states its property or bounds"
        )
    kept = {
        k: v for k, v in record.items() if k not in ("schema_version", "source", "reason_codes")
    }
    return _finish(record["source"], kept | {"property": checked, "bounds": bounds})


ADAPTERS: Mapping[str, Callable[[bytes, SourceRef, str], dict[str, Any]]] = {
    "tlc-log": tlc_log,
    "tla-manifest": tla_manifest,
    "quorum-availability": quorum_result,
}


def read(adapter: str, data: bytes, source: SourceRef, case: str) -> dict[str, Any]:
    """Convert exactly the bytes that `source` names."""
    if digest_bytes(data) != source.digest:
        raise OcError(Reason.DIGEST_MISMATCH, "the record differs from its reference")
    try:
        return ADAPTERS[adapter](data, source, case)
    except (KeyError, TypeError, AttributeError, ValueError):
        raise _unreadable("the file does not have the expected layout") from None
