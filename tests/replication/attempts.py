"""Invented attempts to repeat an invented result.

`Pair` holds one source, request, authorization and attempt. Tests change a
member, then call `seal()`, which binds the digests again. Every person, run and
number is made up. Run `python tests/replication/attempts.py` to rewrite the
committed fixture; a test fails if it differs.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import digest_bytes, pretty
from oc.replication.compare import compare, record_digest

FIXTURE = oc_testing.FIXTURES / "replication"
AUTHOR, OTHER, OWNER = "synthetic-author", "synthetic-other", "synthetic-owner"
REVIEWER = "synthetic-reviewer"
AS_OF = "2026-03-01T00:00:00Z"
AGENT = {"identity_ref": "synthetic-agent", "kind": "agent", "controller": AUTHOR}


def digest(text: str) -> str:
    return digest_bytes(f"invented {text}".encode())


def person(name: str) -> dict[str, Any]:
    return {"identity_ref": name, "kind": "human", "controller": name}


def source() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "attempt_id": "source",
        "study": "synthetic-queue",
        "request_digest": None,
        "operator": person(AUTHOR),
        "environment": {
            "run_id": "9000000001",
            "controller": AUTHOR,
            "digest": digest("environment"),
        },
        "implementation": {"digest": digest("program"), "derived_from_source": False},
        "data": {
            "basis": "execution",
            "inputs": [digest("arrival model")],
            "seeds": ["seed-1"],
            "output_digest": digest("raw output"),
        },
        "cases": {
            "ledger_digest": digest("ledger"),
            "planned": 41,
            "completed": 41,
            "failed": 0,
            "excluded": 0,
            "missing": [],
        },
        "state": "COMPLETED",
        "ci_conclusion": "success",
        "started_at": "2026-01-10T10:00:00Z",
        "completed_at": "2026-01-10T11:00:00Z",
        "result_digest": digest("result"),
        "metrics": [
            {"metric": "mean-wait", "unit": "minutes", "value": "-1.50"},
            {"metric": "served", "unit": "customers", "value": "4000"},
        ],
        "conclusion": "SUPPORTED",
        "deviations": [],
        "evidence": [digest("source receipt")],
    }


class Pair:
    """An independent replication that agrees with its source, unless changed."""

    def __init__(self, name: str = "replication-1") -> None:
        self.source = source()
        self.request: dict[str, Any] = {
            "schema_version": "1.0",
            "request_id": f"request-{name}",
            "study": "synthetic-queue",
            "target": "",
            "planned_label": "INDEPENDENT_REPLICATION",
            "requested_by": AUTHOR,
            "frozen_at": "2026-02-01T00:00:00Z",
            "operator": OTHER,
            "owner_ref": OWNER,
            "owner_only": False,
            "environment": {"independent": True, "description": "a machine the author cannot use"},
            "data": {
                "basis": "execution",
                "inputs": [digest("arrival model")],
                "seeds": ["seed-2"],
            },
            "implementation": {"separate": True, "digest": None},
            "cases": {"ledger_digest": digest("ledger"), "planned": 41},
            "tolerances": [
                {"metric": "mean-wait", "unit": "minutes", "kind": "absolute", "limit": "0.25"},
                {"metric": "served", "unit": "customers", "kind": "relative", "limit": "0.05"},
            ],
            "compute_limit": "one hour on one machine",
            "evidence_locator": f"synthetic/{name}",
        }
        self.authorization: dict[str, Any] | None = {
            "schema_version": "1.0",
            "request_digest": "",
            "authorized_by": OWNER,
            "kind": "human",
            "authorized_at": "2026-02-02T00:00:00Z",
            "expires": None,
            "receipt_digest": digest("owner decision"),
        }
        self.attempt = source() | {
            "attempt_id": name,
            "request_digest": "",
            "operator": person(OTHER),
            "environment": {
                "run_id": f"other-{name}",
                "controller": OTHER,
                "digest": digest("other environment"),
            },
            "implementation": {"digest": digest("other program"), "derived_from_source": False},
            "data": {
                "basis": "execution",
                "inputs": [digest("arrival model")],
                "seeds": ["seed-2"],
                "output_digest": digest(f"raw output of {name}"),
            },
            "ci_conclusion": None,
            "started_at": "2026-02-03T00:00:00Z",
            "completed_at": "2026-02-03T01:00:00Z",
            "result_digest": digest(f"result of {name}"),
            "metrics": [
                {"metric": "mean-wait", "unit": "minutes", "value": "-1.4"},
                {"metric": "served", "unit": "customers", "value": "4100"},
            ],
            "evidence": [digest(f"receipt of {name}")],
        }

    def seal(self) -> Pair:
        self.request["target"] = record_digest("attempt", self.source)
        bound = record_digest("request", self.request)
        self.attempt["request_digest"] = bound
        if self.authorization is not None:
            self.authorization["request_digest"] = bound
        return self

    def report(self) -> dict[str, Any]:
        """Compares the records as they are, sealed or not."""
        return compare(self.source, self.request, self.attempt, self.authorization)


def pair(planned_label: str = "INDEPENDENT_REPLICATION", name: str = "replication-1") -> Pair:
    """A sealed pair that earns the given label."""
    found = Pair(name)
    request, attempt, original = found.request, found.attempt, found.source
    request["planned_label"] = planned_label
    if planned_label != "INDEPENDENT_REPLICATION":
        request["environment"]["independent"] = False
    if planned_label in ("SAME_SOURCE_REPLAY", "ALTERNATIVE_IMPLEMENTATION"):
        request["data"]["seeds"] = attempt["data"]["seeds"] = ["seed-1"]
    if planned_label in ("SAME_SOURCE_REPLAY", "FRESH_REPEAT"):
        request["implementation"]["separate"] = False
        attempt["implementation"] = copy.deepcopy(original["implementation"])
    if planned_label == "INDEPENDENT_RECOUNT":
        request["data"] |= {"basis": "recorded_output", "seeds": ["seed-1"]}
        attempt["data"] = copy.deepcopy(original["data"]) | {"basis": "recorded_output"}
    return found.seal()


def failed() -> Pair:
    """An independent replication that finds no shorter wait."""
    found = pair(name="replication-2")
    found.attempt["metrics"][0]["value"] = "0.10"
    found.attempt["conclusion"] = "REFUTED"
    return found.seal()


def incomplete() -> Pair:
    found = pair(name="replication-3")
    found.attempt["cases"] |= {"completed": 40, "missing": ["two-d07"]}
    found.attempt["state"] = "PARTIAL"
    return found.seal()


def source_controlled_host() -> Pair:
    found = Pair("replication-shared-controller")
    found.source["environment"]["controller"] = "synthetic-cluster"
    found.attempt["environment"]["controller"] = AUTHOR
    return found.seal()


def confirmation(report: dict[str, Any], identity: str = REVIEWER) -> dict[str, Any]:
    return {
        "receipt_digest": digest("confirmation"),
        "subject_digest": report["report_digest"],
        "decision_type": "replication_confirmation",
        "role": "verifier",
        "identity_ref": identity,
        "decided_at": "2026-02-10T00:00:00Z",
        "expires": None,
    }


def fixture() -> dict[str, bytes]:
    files: dict[str, Any] = {"source.json": source()}
    for folder, item in (
        ("agrees", pair()),
        ("disagrees", failed()),
        ("incomplete", incomplete()),
        ("source-controlled-host", source_controlled_host()),
    ):
        files |= {
            f"{folder}/request.json": item.request,
            f"{folder}/authorization.json": item.authorization,
            f"{folder}/attempt.json": item.attempt,
            f"{folder}/report.json": item.report(),
        }
        if folder == "source-controlled-host":
            files[f"{folder}/source.json"] = item.source
    decision = confirmation(files["agrees/report.json"])
    files["decisions.json"] = {"schema_version": "1.0", "decisions": [decision]}
    return {name: pretty(value).encode() for name, value in files.items()}


if __name__ == "__main__":
    oc_testing.write_tree(FIXTURE, fixture())
