"""An invented release and an invented sealed suite.

Run `python tests/qualification/bundles.py` to rewrite the committed fixtures.
The "sealed" cases are copies of the public ones under other names. They show
that the gate works. They are not private, not independent and not committed.
"""

from __future__ import annotations

import copy
import dataclasses
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from evaluation import bundles as evaluation_bundles
from evaluation.cases import CASES, C
from oc.core.canonical import digest_bytes, digest_object, pretty
from oc.core.interfaces import HumanDecision
from oc.evaluation.criteria import load_criteria
from oc.evaluation.harness import run
from oc.evaluation.mock import Lookup, Puppet
from oc.evaluation.report import aggregate, score_submission
from oc.evaluation.scorer import scorer_identity
from oc.evaluation.suite import Grant, KeyStore, Role, Suite
from oc.evaluation.taxonomy import FAMILIES
from oc.qualification.documents import seal
from oc.qualification.release import PLANNED_ISSUES, readiness

ROOT = oc_testing.FIXTURES / "qualification"

NOW = "2026-01-20T12:00:00Z"
CHECKS = ["Tests", "Static checks"]
IMPLEMENTERS = ["implementer-one", "implementer-two"]


def name(text: str) -> str:
    return digest_bytes(f"synthetic {text}".encode())


def release(**changes: Any) -> dict[str, Any]:
    """Five areas, all published and checked."""
    areas = [
        {
            "area": area,
            "issues": sorted(PLANNED_ISSUES)[number - 1 :: 5],
            "revision": f"git:{number:040x}",
            "required_checks": CHECKS,
            "required_interfaces": [f"{area}/result"],
            "published_interfaces": [f"{area}/result", f"{area}/extra"],
            "open_defects": [],
        }
        for number, area in enumerate(("claims", "index", "retrieval", "review", "router"), 1)
    ]
    runs = [
        {
            "revision": area["revision"], "name": check, "status": "completed",
            "conclusion": "success",
        }
        for area in areas for check in CHECKS
    ]  # fmt: skip
    return {
        "schema_version": "1.0",
        "release_id": "synthetic-candidate",
        "areas": areas,
        "check_runs": runs,
    } | changes


def sealed_cases() -> list[C]:
    """Twenty per family, six of them refusals, as in the plan."""
    made = []
    for family in FAMILIES:
        for refuse, count in ((False, 14), (True, 6)):
            pool = [c for c in CASES if c.family == family and (c.refuse is not None) == refuse]
            for number in range(count):
                item = dataclasses.replace(copy.deepcopy(pool[number % len(pool)]))
                item.id = f"{item.id}.copy{number}"
                made.append(item)
    return made


class Oracle(Puppet):
    """Test only: a perfect system on a sealed suite, reported as if it were real."""

    basis = "MEASURED"

    def __init__(self, suite: Suite, keys: KeyStore, wrong: Sequence[str] = ()) -> None:
        self.route = "grounded"
        self._keys, self._order = keys, list(suite.cases)
        self._mistakes = {}
        self._wrong = set(wrong)

    def respond(self, view: dict[str, Any], gateway: Any) -> Any:
        self._mistakes = (
            dict.fromkeys(range(12), "refuse") if view["case_id"] in self._wrong else {}
        )
        return super().respond(view, gateway)

    def configuration(self) -> dict[str, Any]:
        return {"system": "synthetic oracle"}


@dataclasses.dataclass
class Sealed:
    suite: Suite
    keys: KeyStore
    report: dict[str, Any]
    baseline: dict[str, Any]

    def score(self, wrong: Sequence[str]) -> dict[str, Any]:
        submission = run(self.suite, Oracle(self.suite, self.keys, wrong))
        return aggregate(score_submission(self.suite, self.keys, submission))


def sealed(root: Path) -> Sealed:
    files = evaluation_bundles.build(sealed_cases(), split="qualification")
    oc_testing.write_tree(root, files)
    (root / "keys").chmod(0o700)
    for path in (root / "keys").iterdir():
        path.chmod(0o600)
    suite = Suite.load(root)
    grant = Grant("evaluator-one", Role.EVALUATOR, suite.digest)
    keys = KeyStore(root / "keys", suite, grant, implementers=IMPLEMENTERS)
    made = Sealed(suite, keys, {}, {})
    made.report = made.score(())
    made.baseline = aggregate(score_submission(suite, keys, run(suite, Lookup())))
    return made


def components() -> dict[str, Any]:
    return {
        "system": digest_object("evaluated_system", {"system": "synthetic oracle"}),
        "model": name("model"),
        "policy": name("policy"),
        "index": name("index"),
        "environment": name("environment"),
        "scorer": scorer_identity()["digest"],
        "criteria": digest_object("evaluation_criteria", load_criteria("qualification")),
        "code": "fixture:synthetic-candidate",
    }


def conditions(suite_digest: str) -> dict[str, Any]:
    pinned = components()
    return seal("conditions", {
        "schema_version": "1.0", "policy_revision": pinned["policy"],
        "environment_digest": pinned["environment"], "index_digest": pinned["index"],
        "scorer_digest": pinned["scorer"], "suite_digest": suite_digest,
        "source_snapshot_digest": name("invented source snapshot"),
        "as_of": "2026-01-19T00:00:00Z", "allowed_tools": ["evaluation.read"],
        "ceilings": {
            "max_attempts_per_case": 2, "max_wall_ms_per_case": 10_000,
            "max_tokens_per_case": 10_000, "max_cost_microusd_per_case": 3_000,
        },
    })  # fmt: skip


class Reviews:
    """Answers with every decision it has, so callers must check the subject."""

    def __init__(self) -> None:
        self.held: list[HumanDecision] = []

    def add(self, kind: str, subject: str, person: str, role: str = "verifier") -> None:
        self.held.append(
            HumanDecision(
                name(f"receipt {len(self.held)}"), subject, kind, role, person,
                "2026-01-20T09:00:00Z", None,
            )
        )  # fmt: skip

    def decisions(self, subject_digest: str, as_of: str) -> Sequence[HumanDecision]:
        return list(self.held)


def stale() -> dict[str, Any]:
    """A check that passed on an older revision, and one that was skipped."""
    document = release(release_id="synthetic-stale")
    document["check_runs"][0]["revision"] = f"git:{99:040x}"
    document["check_runs"][3]["conclusion"] = "skipped"
    return document


def build() -> dict[str, bytes]:
    files = {}
    for folder, document in (("complete", release()), ("stale", stale())):
        files[f"{folder}/release.json"] = pretty(document).encode()
        files[f"{folder}/readiness.json"] = pretty(readiness(document)).encode()
    return files


if __name__ == "__main__":
    oc_testing.write_tree(ROOT, build())
