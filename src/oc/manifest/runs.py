"""Recorded executions: the Actions record of a run and a case ledger.

Both are read as evidence of what happened. Failed attempts and failed cases
stay in the output; nothing is dropped because a later attempt succeeded.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from oc.core.canonical import digest_bytes
from oc.core.contracts import Outcome, parse_time
from oc.core.errors import OcError
from oc.manifest.findings import Findings
from oc.manifest.reasons import ManifestReason as R
from oc.manifest.records import HEX40, HEX64, parse_object

RUN_ID = re.compile(r"[1-9][0-9]*")
CASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
CASE_STATES = ("completed", "censored", "failed", "missing")
# How a stopped attempt ended, in the words of the Actions API.
INTERRUPTED = frozenset({"cancelled", "timed_out", "stale", "startup_failure"})


@dataclass(frozen=True, slots=True)
class Attempt:
    number: int
    conclusion: str | None
    event: str | None
    actor: str | None
    head_sha: str | None
    started_at: str | None
    completed_at: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt": self.number,
            "conclusion": self.conclusion,
            "event": self.event,
            "actor": self.actor,
            "head_sha": self.head_sha,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
        }


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    attempts: tuple[Attempt, ...]
    digest: str


def _invalid(where: str, detail: str) -> OcError:
    return OcError(R.MANIFEST_RECORD_INVALID, detail, where=where)


def read_run(data: bytes, where: str) -> RunRecord:
    """Parse a record written by the website's scripts/collect_run_record.py."""
    record = parse_object(data, where)
    run_id, attempts = str(record.get("run_id")), record.get("attempts")
    if not RUN_ID.fullmatch(run_id) or not isinstance(attempts, dict) or not attempts:
        raise _invalid(where, "not the record of one run")
    if any(not RUN_ID.fullmatch(key) or len(key) > 10 for key in attempts):
        raise _invalid(where, "an attempt has no number")
    numbers = sorted(int(key) for key in attempts)
    if numbers != list(range(1, len(numbers) + 1)):
        raise OcError(R.MANIFEST_ATTEMPT_AMBIGUOUS, "an attempt is not recorded", where=where)
    found: list[Attempt] = []
    for number in numbers:
        entry = attempts[str(number)]
        if not isinstance(entry, dict) or str(entry.get("id")) != run_id:
            raise _invalid(where, "an attempt belongs to another run")
        if str(entry.get("run_attempt")) != str(number):
            raise _invalid(where, "the recorded attempt number does not match its slot")
        actor = entry.get("actor")
        if actor is not None and (
            not isinstance(actor, dict) or not isinstance(actor.get("login"), str)
        ):
            raise _invalid(where, "the run actor is invalid")
        optional = ("conclusion", "event", "head_sha", "run_started_at", "updated_at")
        if any(entry.get(key) is not None and not isinstance(entry[key], str) for key in optional):
            raise _invalid(where, "an attempt has malformed metadata")
        if entry.get("head_sha") is not None and not HEX40.fullmatch(entry["head_sha"]):
            raise _invalid(where, "the recorded source commit is invalid")
        for key in ("run_started_at", "updated_at"):
            if entry.get(key) is not None:
                parse_time(entry[key], where)
        if entry.get("run_started_at") and entry.get("updated_at"):
            if entry["run_started_at"] > entry["updated_at"]:
                raise _invalid(where, "the attempt ends before it starts")
        found.append(
            Attempt(
                number=number,
                conclusion=entry.get("conclusion"),
                event=entry.get("event"),
                actor=actor.get("login") if isinstance(actor, dict) else None,
                head_sha=entry.get("head_sha"),
                started_at=entry.get("run_started_at"),
                completed_at=entry.get("updated_at"),
            )
        )
    return RunRecord(run_id, tuple(found), digest_bytes(data))


@dataclass(frozen=True, slots=True)
class Ledger:
    """`rows` are the readable rows, in file order, failed and duplicate ones included."""

    rows: tuple[Mapping[str, Any], ...]
    counts: Mapping[str, int]
    duplicates: tuple[str, ...]
    interrupted: bool
    findings: Findings = field(compare=False)
    digest: str

    @property
    def planned(self) -> int:
        return len({row["case_id"] for row in self.rows})

    def to_dict(self) -> dict[str, Any]:
        return {
            "rows": len(self.rows),
            **{state: self.counts[state] for state in CASE_STATES},
            "duplicates": list(self.duplicates),
            "interrupted": self.interrupted,
        }


def _consistent(row: Mapping[str, Any]) -> bool:
    """Whether the row's state agrees with the evidence it carries."""
    state, output, failure = row.get("status"), row.get("output_sha256"), row.get("failure")
    if state in ("completed", "censored"):
        return isinstance(output, str) and HEX64.fullmatch(output) is not None and failure is None
    if state == "failed":
        return output is None and isinstance(failure, dict)
    return state == "missing" and output is None and failure is None


def read_ledger(data: bytes, where: str) -> Ledger:
    """Parse a JSON Lines case ledger.

    A writer that was stopped leaves a last line without a newline. That line is
    reported as an interruption even if it happens to parse.
    """
    findings = Findings()
    interrupted = not data.endswith(b"\n")
    lines = data.split(b"\n")
    tail = lines.pop()
    if interrupted:
        findings.fail("ledger-complete", R.MANIFEST_LEDGER_INTERRUPTED, where)
    rows: list[Mapping[str, Any]] = []
    for number, line in enumerate(lines + ([tail] if interrupted else []), 1):
        if not line.strip():
            continue
        try:
            row = parse_object(line, where)
        except OcError:
            row = {}
        case, failure = row.get("case_id"), row.get("failure")
        readable = (
            isinstance(case, str)
            and CASE_ID.fullmatch(case) is not None
            and row.get("status") in CASE_STATES
            and (failure is None or isinstance(failure, dict))
        )
        if not readable or not _consistent(row):
            if not (interrupted and number == len(lines) + 1):
                findings.fail("ledger-rows", R.MANIFEST_LEDGER_INVALID, f"line {number}")
        if readable:
            # Keep interpretable rows for downstream diagnostics without clearing the failure.
            rows.append(row)
    seen = Counter(str(row["case_id"]) for row in rows)
    duplicates = tuple(sorted(case for case, count in seen.items() if count > 1))
    for case in duplicates:
        findings.fail("ledger-rows", R.MANIFEST_LEDGER_INVALID, case)
    counts = Counter(str(row["status"]) for row in rows)
    if not rows or counts["missing"]:
        findings.fail("ledger-complete", R.MANIFEST_LEDGER_INCOMPLETE, where)
    findings.settle("ledger-rows")
    findings.settle("ledger-complete")
    return Ledger(tuple(rows), counts, duplicates, interrupted, findings, digest_bytes(data))


def bind_ledger(
    ledger: Ledger, receipt: Mapping[str, Any], planned: int | None, findings: Findings
) -> bool:
    """Check that the reviewed rows belong to the selected run and attempt."""
    key = (str(receipt.get("run_id")), str(receipt.get("attempt")))
    if any((str(row.get("run_id")), str(row.get("attempt"))) != key for row in ledger.rows):
        findings.fail("ledger-binding", R.MANIFEST_LEDGER_RUN_MISMATCH, "run_id and attempt")
    if planned is not None and ledger.planned != planned:
        findings.fail("ledger-coverage", R.MANIFEST_LEDGER_INCOMPLETE, "planned_cases")
    return not any(
        item.outcome is Outcome.FAIL and item.check.startswith("ledger-") for item in findings.items
    )


def settle_attempt(
    receipt: Mapping[str, Any], record: RunRecord | None, findings: Findings
) -> tuple[Attempt | None, Sequence[Attempt]]:
    """The attempt that produced a package, and every attempt of its run."""
    run_id, number = str(receipt.get("run_id")), str(receipt.get("attempt"))
    named = RUN_ID.fullmatch(run_id) and RUN_ID.fullmatch(number)
    if not named:
        findings.fail("run-attempt", R.MANIFEST_ATTEMPT_AMBIGUOUS, "receipt.json")
    if record is None:
        findings.unknown("run-record", R.MANIFEST_RUN_RECORD_MISSING, run_id)
        return None, ()
    if not named:
        return None, record.attempts
    if record.run_id != run_id:
        findings.fail("run-record", R.MANIFEST_RUN_MISMATCH, run_id)
        return None, ()
    chosen = next((a for a in record.attempts if str(a.number) == number), None)
    if chosen is None:
        findings.fail("run-attempt", R.MANIFEST_ATTEMPT_AMBIGUOUS, run_id)
        return None, record.attempts
    if chosen.head_sha != receipt.get("source_commit") or (
        chosen.event is not None and receipt.get("event") not in (None, chosen.event)
    ):
        findings.fail("run-record", R.MANIFEST_RUN_MISMATCH, run_id)
        return None, record.attempts
    for date_field in ("started_at", "completed_at"):
        recorded = receipt.get(date_field)
        if recorded is None:
            continue
        try:
            moment = parse_time(recorded, date_field)
        except (OcError, TypeError):
            findings.fail("run-record", R.MANIFEST_RUN_MISMATCH, date_field)
            continue
        if (
            chosen.started_at
            and moment < parse_time(chosen.started_at)
            or chosen.completed_at
            and moment > parse_time(chosen.completed_at)
        ):
            findings.fail("run-record", R.MANIFEST_RUN_MISMATCH, date_field)
    if chosen.conclusion != "success":
        findings.fail("run-attempt", R.MANIFEST_RUN_UNSUCCESSFUL, run_id)
    findings.settle("run-record")
    findings.settle("run-attempt")
    return chosen, record.attempts
