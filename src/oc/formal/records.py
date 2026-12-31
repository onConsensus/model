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
from oc.core.contracts import SourceRef, check_version
from oc.core.errors import OcError, Reason
from oc.core.paths import line_span
from oc.core.schema import validate
from oc.formal.checker_scope import capture_fields
from oc.formal.reasons import FormalReason as Code
from oc.systems.quorum import intersection, majority, quorums_of_size

MAX_WITNESS = 200
OVERLAP = "Every majority of the first set shares a member with every majority of the second"


def _unreadable(detail: str) -> OcError:
    return OcError(Code.FORMAL_RECORD_UNREADABLE, detail)


def _record(source: SourceRef | None, **fields: Any) -> dict[str, Any]:
    origin = None
    if source is not None:
        origin = {
            "source_id": source.source_id,
            "digest": source.digest,
            "path": source.path,
            "repository": source.repository,
            "revision": source.revision,
        }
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
COMPLETION = re.compile(r"^Model checking completed\. No error has been found\.[ \t]*$", re.M)
COUNTS = re.compile(
    rf"([\d,]+) states generated{RATE}, ([\d,]+) distinct states found{RATE}, "
    r"([\d,]+) states left on queue"
)
BROKEN = re.compile(
    r"^Error: (?:Invariant|Property|Action property) (.{1,300}?) (?:is|was) violated"
    r"(?:[.:]| by the initial state:)?[ \t]*$",
    re.M,
)
VIOLATED = re.compile(r"^Error: (?:Deadlock reached|Temporal properties were violated)\.", re.M)
TRACE_HEADER = "Error: The following behavior constitutes a counter-example:"
STEP = re.compile(r"^(?:State )?(\d+):[ \t]*<([^>\n]{1,300})>?")
LOOP = re.compile(r"^(?:(?:State \d+:[ \t]*)?Back to state \d+|(?:State )?\d+:[ \t]*Stuttering)\b")
TIMEOUT = re.compile(
    r"^(?:Error: )?(?:TLC (?:was stopped after a timeout|timed out)|Timeout)\b", re.M
)


def _tlc_witness(data: bytes, text: str, offset: int) -> dict[str, Any] | None:
    """Keep ordered state labels and the original source locator, including loop markers."""
    first = last = count = 0
    labels: list[str] = []
    loop = None
    # Keep only a sample of labels. The locator preserves the full behaviour.
    for line_no, line in enumerate(text.split("\n"), 1):
        if line_no < offset:
            continue
        step = STEP.match(line)
        if step:
            first = first or line_no
            last = line_no
            count += 1
            if len(labels) < MAX_WITNESS:
                labels.append(f"{step[1]}: {step[2]}")
        elif first and LOOP.match(line):
            loop = line
            last = line_no
            break
        elif first and (line.startswith("Error:") or COUNTS.search(line)):
            break
        elif first and line:
            last = line_no
    if not count:
        return None
    witness: dict[str, Any] = {
        "size": count,
        "smallest": None,
        "items": labels,
        "locator": {
            "start_line": first,
            "end_line": last,
            "span_digest": digest_bytes(line_span(data, first, last)),
        },
    }
    if loop is not None:
        witness["loop"] = loop
    return witness


def tlc_log(data: bytes, source: SourceRef, case: str) -> dict[str, Any]:
    """A saved TLC log. It names neither the constants nor a property that held."""
    try:
        text = data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise _unreadable("the log is not UTF-8") from None
    versions = VERSION.findall(text)
    if len(versions) != 1:
        raise _unreadable("expected one TLC run with one version banner")
    counts = COUNTS.findall(text)
    left = int(counts[-1][2].replace(",", "")) if counts else None
    simulated = "Simulation" in text
    broken = BROKEN.search(text)
    violation = broken or VIOLATED.search(text)
    witness = None
    if violation:
        outcome = "VIOLATED"
        marker = text.find(TRACE_HEADER, violation.end())
        offset = marker if marker >= 0 else violation.start()
        witness = _tlc_witness(data, text, 1 + text.count("\n", 0, offset))
    elif TIMEOUT.search(text):
        outcome = "TIMEOUT"
    elif re.search(r"^Error:", text, re.M):
        outcome = "ERROR"
    elif COMPLETION.search(text) and left == 0:
        outcome = "PASSED"
    else:
        # The log stops before the checker reports a result.
        outcome = "UNKNOWN"
    return _record(
        source,
        record_id=case,
        kind="MODEL_CHECK",
        checker="TLC",
        checker_version=versions[0],
        property=broken[1] if broken else None,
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
        basis="EXPECTED",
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


LEAN_REPORT_FIELDS = frozenset(
    {
        "schema_version",
        "checker_version",
        "property",
        "bounds",
        "exhaustive",
        "outcome",
        "cases",
        "witness",
        "artifact",
    }
)


def lean_report(data: bytes, source: SourceRef, case: str) -> dict[str, Any]:
    """Convert a normalized, recorded Lean result supplied by an authorized reader."""
    parsed = loads(data)
    check_version(parsed)
    if "scope" in parsed:
        return _record(source, record_id=case, **capture_fields(data, source, "Lean"))
    if parsed.keys() != LEAN_REPORT_FIELDS:
        raise _unreadable("the normalized Lean report does not name its complete scope")
    fields = {
        key: value for key, value in parsed.items() if key not in ("schema_version", "artifact")
    }
    if parsed["artifact"] is not None:
        fields["artifact"] = SourceRef.from_dict(parsed["artifact"]).to_dict()
    return _record(source, record_id=case, kind="PROOF_CHECK", checker="Lean", **fields)


def tlc_report(data: bytes, source: SourceRef, case: str) -> dict[str, Any]:
    """Read an exact normalized TLC capture with pinned configuration and scope."""
    return _record(source, record_id=case, **capture_fields(data, source, "TLC"))


def is_expected(record: Mapping[str, Any]) -> bool:
    """Preserve the distinction for legacy imports of expected outcomes too."""
    return (
        record.get("basis") == "EXPECTED" or record["checker"] == "TLC, as listed in the manifest"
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


def is_builtin_enumeration(record: Mapping[str, Any]) -> bool:
    return (
        record["source"] is None
        and record["kind"] == "ENUMERATION"
        and record["checker"] == "oc.systems.quorum"
    )


def matches_enumeration(record: Mapping[str, Any]) -> bool:
    """Recompute a local enumeration before accepting a source-less pass."""
    bounds = record["bounds"]
    if [bound["name"] for bound in bounds] != ["first members", "second members"]:
        return False
    try:
        expected = enumerate_majorities(*(bound["value"].split(", ") for bound in bounds))
    except OcError:
        return False
    return expected == record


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
    "lean-report": lean_report,
    "tlc-report": tlc_report,
}


def read(adapter: str, data: bytes, source: SourceRef, case: str) -> dict[str, Any]:
    """Convert exactly the bytes that `source` names."""
    if digest_bytes(data) != source.digest:
        raise OcError(Reason.DIGEST_MISMATCH, "the record differs from its reference")
    try:
        record = ADAPTERS[adapter](data, source, case)
        validate(record, "v1/formal/record.schema.json")
        return record
    except (KeyError, TypeError, AttributeError, ValueError):
        raise _unreadable("the file does not have the expected layout") from None
