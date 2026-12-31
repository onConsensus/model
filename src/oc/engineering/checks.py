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
from oc.core.paths import safe_relpath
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
    excerpts = [*result["required"], *(repeat["job"] for repeat in result["repeats"])]
    for job in result["jobs"]:
        excerpts.extend([job["job"], *job["log"], *(step["name"] for step in job["steps"])])
        numbers = [step["number"] for step in job["steps"]]
        if len(set(numbers)) != len(numbers):
            raise OcError(R.ENGINEERING_RECORD_INVALID, "step numbers must be unique within a job")
    if any(
        _SECRETS.search(line) or re.search(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]", line)
        for line in excerpts
    ):
        raise OcError(
            R.ENGINEERING_LOG_NOT_REDACTED, "a diagnostic field needs redaction or control removal"
        )
    names = [job["job"] for job in result["jobs"]]
    if len(set(names)) != len(names) or result["attempt"] > result["latest_attempt"]:
        raise OcError(R.ENGINEERING_RECORD_INVALID, "jobs repeat or the attempts disagree")
    paths = [safe_relpath(item["path"]) for item in result["changed"]]
    if len(set(paths)) != len(paths) or any(
        item["lines"] and item["lines"][0] > item["lines"][1] for item in result["changed"]
    ):
        raise OcError(
            R.ENGINEERING_RECORD_INVALID, "change paths repeat or their ranges are reversed"
        )
    safe_relpath(result["workflow"])
    return result


def signature(log: Sequence[str]) -> str:
    """Digest of a log without times, durations and hashes, to compare two runs."""
    return digest_object("failure_signature", [_NOISE.sub("#", line).strip() for line in log])


def _states(jobs: Mapping[str, Any], workflow: Workflow | None) -> dict[str, str]:
    states = {name: _CONCLUSIONS.get(job["conclusion"], "UNKNOWN") for name, job in jobs.items()}
    if workflow:
        needs = {job.job_id: job.needs for job in workflow.jobs}
        for name in workflow.dependency_order():
            if name in jobs and jobs[name]["conclusion"] == "skipped":
                blocked = any(states.get(need) != "PASSED" for need in needs.get(name, ()))
                states[name] = "BLOCKED" if blocked else "SKIPPED"
    return states


def _reproducibility(record: Mapping[str, Any], job: Mapping[str, Any]) -> str:
    """Whether the failure comes back at this exact commit. Two failures that look
    alike are needed; a single one, or one at another commit, shows nothing."""
    same = [
        run
        for run in record["repeats"]
        if run["job"] == job["job"] and run["revision"] == record["head"]
    ]
    if any(run["outcome"] == "passed" for run in same):
        return "FLAKY"
    if not any(re.search(r"\w", _NOISE.sub("", line)) for line in job["log"]):
        return "UNKNOWN"
    mark = signature(job["log"])
    if any(run["outcome"] == "failed" and run["signature"] == mark for run in same):
        return "REPRODUCED"
    return "UNKNOWN"


def classify(record: Mapping[str, Any], workflow: Workflow | None) -> list[dict[str, Any]]:
    """One entry for each recorded or required job, in name order."""
    jobs = {job["job"]: job for job in record["jobs"]}
    stale = (
        record["head"] != record["expected_head"] or record["attempt"] != record["latest_attempt"]
    )
    states = _states(jobs, workflow) if not stale else {}
    result = []
    for name in sorted({*jobs, *record["required"]}):
        state = "STALE" if stale else states.get(name, "MISSING")
        failing = [
            {"number": step["number"], "name": step["name"]}
            for step in (jobs[name]["steps"] if name in jobs else [])
            if step["conclusion"] in ("failure", "startup_failure", "timed_out")
        ]
        result.append(
            {
                "job": name,
                "state": state,
                "required": name in record["required"],
                "satisfied": state == "PASSED",
                "reason": REASONS.get(state),
                "failing_step": min(failing, key=lambda step: step["number"]) if failing else None,
                "reproducibility": _reproducibility(record, jobs[name])
                if state in ("FAILED", "TIMED_OUT")
                else "NOT_APPLICABLE",
            }
        )
    return result
