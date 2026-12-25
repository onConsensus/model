"""What one CI run really says about one commit.

GitHub counts a skipped job as good enough for a required check. This does not:
only a job that ran and succeeded at the expected commit satisfies one.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.engineering.reasons import EngineeringReason as R
from oc.engineering.workflows import Workflow

_SECRETS = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{16}|github_pat_|sk-[A-Za-z0-9_-]{16}|AKIA[0-9A-Z]{16}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY|://[^/\s:@]+:[^/\s@]+@|"
    r"(?i:\b(?:authorization|password|secret|api[_-]?key|token)\b['\"]?\s*[:=]\s*(?!\*{3})[^\s*])|"
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
)
_NOISE = re.compile(r"\d{4}-\d\d-\d\d[T ][\d:.]+Z?|\b[0-9a-f]{7,64}\b|\b\d+(?:\.\d+)?m?s\b")

# state -> reason. PASSED has none.
REASONS = {
    "FAILED": R.ENGINEERING_CHECK_FAILED,
    "TIMED_OUT": R.ENGINEERING_CHECK_FAILED,
    "SKIPPED": R.ENGINEERING_CHECK_SKIPPED,
    "BLOCKED": R.ENGINEERING_CHECK_BLOCKED,
    "CANCELLED": R.ENGINEERING_CHECK_CANCELLED,
    "STALE": R.ENGINEERING_RUN_STALE,
    "PENDING": R.ENGINEERING_CHECK_PENDING,
    "MISSING": R.ENGINEERING_CHECK_MISSING,
    "UNKNOWN": R.ENGINEERING_CHECK_UNKNOWN,
}
_CONCLUSIONS = {
    "success": "PASSED",
    "failure": "FAILED",
    "startup_failure": "FAILED",
    "timed_out": "TIMED_OUT",
    "cancelled": "CANCELLED",
    "action_required": "BLOCKED",
    "stale": "STALE",
    None: "PENDING",
}


def check_record(record: Any) -> dict[str, Any]:
    """A valid record with a redacted log, or a refusal."""
    check_version(record)
    validate(record, "v1/engineering/check_record.schema.json")
    result: dict[str, Any] = record
    if any(_SECRETS.search(line) for job in result["jobs"] for line in job["log"]):
        raise OcError(R.ENGINEERING_LOG_NOT_REDACTED, "a log line may hold a secret or an address")
    names = [job["job"] for job in result["jobs"]]
    if len(set(names)) != len(names) or result["attempt"] > result["latest_attempt"]:
        raise OcError(R.ENGINEERING_RECORD_INVALID, "jobs repeat or the attempts disagree")
    return result


def signature(log: Sequence[str]) -> str:
    """Digest of a log without times, durations and hashes, to compare two runs."""
    return digest_object("failure_signature", [_NOISE.sub("#", line).strip() for line in log])


def _state(name: str, jobs: Mapping[str, Any], workflow: Workflow | None) -> str:
    conclusion = jobs[name]["conclusion"]
    if conclusion != "skipped":
        return _CONCLUSIONS.get(conclusion, "UNKNOWN")
    job = workflow.job(name) if workflow else None
    if job is None:
        return "UNKNOWN"  # without `needs` a skip cannot be told from a block
    needed = [_state(need, jobs, workflow) if need in jobs else "MISSING" for need in job.needs]
    return "BLOCKED" if any(state != "PASSED" for state in needed) else "SKIPPED"


def _reproducibility(record: Mapping[str, Any], job: Mapping[str, Any]) -> str:
    """Whether the failure comes back at this exact commit. Two failures that look
    alike are needed; a single one, or one at another commit, shows nothing."""
    mark = signature(job["log"])
    same = [
        run
        for run in record["repeats"]
        if run["job"] == job["job"] and run["revision"] == record["head"]
    ]
    if any(run["outcome"] == "passed" for run in same):
        return "FLAKY"
    if any(run["signature"] == mark for run in same):
        return "REPRODUCED"
    return "UNKNOWN"


def classify(record: Mapping[str, Any], workflow: Workflow | None) -> list[dict[str, Any]]:
    """One entry for each recorded or required job, in name order."""
    jobs = {job["job"]: job for job in record["jobs"]}
    stale = (
        record["head"] != record["expected_head"] or record["attempt"] != record["latest_attempt"]
    )
    result = []
    for name in sorted({*jobs, *record["required"]}):
        state = "MISSING" if name not in jobs else _state(name, jobs, workflow)
        if stale:
            state = "STALE"
        failing = [
            {"number": step["number"], "name": step["name"]}
            for step in (jobs[name]["steps"] if name in jobs else [])
            if step["conclusion"] in ("failure", "timed_out")
        ]
        result.append(
            {
                "job": name,
                "state": state,
                "required": name in record["required"],
                "satisfied": state == "PASSED",
                "reason": REASONS.get(state),
                "failing_step": failing[0] if failing else None,
                "reproducibility": _reproducibility(record, jobs[name])
                if state in ("FAILED", "TIMED_OUT")
                else "NOT_APPLICABLE",
            }
        )
    return result
