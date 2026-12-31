"""One invented study from its registered protocol to a confirmed replication.

Every step uses the digests the step before produced. A change anywhere has to
show up later, which `test_chain.py` checks. The study, people, runs and numbers
are made up. Run `python tests/replication/chain.py` to rewrite the committed
example; a test fails if it differs.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from editions import releases
from manifest import archive
from oc.core.canonical import pretty
from oc.core.offline import SnapshotPolicy
from oc.design.cases import account, recorded_outcomes
from oc.design.protocol import protocol_ledger, read_protocol
from oc.editions.decisions import SnapshotRegistry
from oc.editions.trace import trace_edition
from oc.manifest.manifest import RightsContext, build_manifest
from oc.manifest.package import read_package
from oc.manifest.records import DirectoryFiles
from oc.manifest.runs import read_ledger, read_run
from oc.replication.compare import compare, record_digest
from oc.replication.history import history
from oc.replication.lineage import lineage
from oc.statistics.analysis import assess
from replication import attempts

FIXTURE = oc_testing.FIXTURES / "replication-chain"
STUDY = archive.STUDY
AS_OF = releases.AS_OF
PROTOCOL = f"methodology/{STUDY}/protocol/v1.json"
GRID = {
    "factors": [
        {
            "name": "toss",
            "levels": None,
            "range": {"from": 1, "to": 8, "step": 1},
            "digits": 0,
        }
    ],
    "constraints": [],
    "case_id": "t{toss}",
    "pair_id": None,
    "split": "evaluation",
    "negative_control": False,
}


class Chain:
    """Runs all steps. Tests change a member first, then read `documents`."""

    def __init__(self) -> None:
        site = archive.Site()
        site.protocol |= {
            "controls": [{"kind": "positive", "name": "biased coin", "expected": "is detected"}],
            "stopping_rule": "all eight tosses are made once",
            "multiplicity": "one share, one rule",
            "missingness": "a lost toss blocks the result",
            "exclusions": "none",
            "unit": "toss",
        }
        self.editions = releases.Editions(released=True, site=site)
        self.changes: dict[str, bytes] = {}
        self.heads = {"replication-1": 3, "replication-2": 5}
        self.confirmed = True
        self.reviewed_digest: str | None = None

    def build(self) -> dict[str, Any]:
        files = self.editions.files() | self.changes
        with TemporaryDirectory() as folder:
            oc_testing.write_tree(Path(folder), files)
            return self._build(DirectoryFiles(Path(folder)), files)

    def _build(self, root: DirectoryFiles, files: dict[str, bytes]) -> dict[str, Any]:
        site = self.editions.site
        # 1. What was registered, and whether every planned case was settled.
        protocol = read_protocol(files[PROTOCOL], PROTOCOL)
        planned = protocol_ledger(files[PROTOCOL], PROTOCOL, [GRID])
        recorded = read_ledger(files[archive.LEDGER], archive.LEDGER)
        accounting = account(planned, recorded_outcomes(recorded), recorded.findings.items)
        # 2. What was packaged, from which inputs.
        policy = SnapshotPolicy(archive.policy())
        manifest = build_manifest(
            root,
            read_package(root, site.package),
            STUDY,
            run=read_run(files[archive.RECORD], archive.RECORD),
            ledger=recorded,
            rights=RightsContext(policy, policy.revision, AS_OF),
        )
        # 3. What the counts support, under the registered rule.
        assessment = assess(self.analysis(5, protocol["digest"]))
        # 4. What was published, and who approved that exact version.
        path = f"{releases.FOLDER}/v1.0/edition.json"
        edition = "sha256:" + self.editions.documents["1.0"]["edition_digest"]
        reviews = [releases.decision(self.reviewed_digest or edition)]
        trace = trace_edition(
            root,
            STUDY,
            "1.0",
            as_of=AS_OF,
            observations=releases.observed(files),
            registry=SnapshotRegistry({"schema_version": "1.0", "decisions": reviews}),
            label="live",
        )
        assert trace["path"] == path
        documents: dict[str, Any] = {
            "1-protocol": protocol,
            "2-case-ledger": planned,
            "3-accounting": accounting,
            "4-manifest": manifest,
            "5-assessment": assessment,
            "6-edition": trace,
        }
        # 5. Attempts to repeat it with new tosses, one of which disagrees.
        source = self.source(documents)
        reports, requests = [], []
        for name, heads in self.heads.items():
            request, allowed, attempt = self.attempt(source, name, heads)
            requests.append(request)
            reports.append(compare(source, request, attempt, allowed))
        decisions = [attempts.confirmation(r) for r in reports if self.confirmed]
        registry = SnapshotRegistry({"schema_version": "1.0", "decisions": decisions})
        return documents | {
            "7-source": source,
            "8-reports": reports,
            "9-history": history(
                source, reports, as_of=AS_OF, requests=requests, registry=registry
            ),
            "10-lineage": lineage(source, reports),
        }

    @staticmethod
    def analysis(heads: int, plan: str) -> dict[str, Any]:
        from statistics import analyses  # the test package of that name

        request = analyses.proportion(heads, 8, study=STUDY, metric="share of heads")
        request["claim"] = {
            "kind": "descriptive",
            "population": "tosses of the invented coin",
            "horizon": None,
        }
        request["observed"]["population"] = "tosses of the invented coin"
        request["observed"]["frame"] = "tosses of the invented coin"
        request["rule"]["plan_digest"] = plan
        return request

    def source(self, documents: dict[str, Any]) -> dict[str, Any]:
        """The original run as an attempt receipt, made from the records above."""
        manifest, accounting = documents["4-manifest"], documents["3-accounting"]
        execution, counts = manifest["execution"], accounting["counts"]
        package = manifest["package"]["manifest_digest"]
        return attempts.source() | {
            "study": STUDY,
            "environment": {
                "run_id": execution["run_id"],
                "controller": attempts.AUTHOR,
                "digest": package,
            },
            "implementation": {
                "digest": "sha256:" + archive.sha(archive.EXPERIMENT),
                "derived_from_source": False,
            },
            "data": {
                "basis": "execution",
                "inputs": ["sha256:" + archive.sha(archive.tosses())],
                "seeds": [],
                "output_digest": None,
            },
            "cases": {
                "ledger_digest": documents["2-case-ledger"]["ledger_digest"],
                "planned": accounting["planned"],
                "completed": counts.get("completed", 0),
                "failed": counts.get("failed", 0),
                "excluded": counts.get("excluded", 0),
                "missing": accounting["unrecorded"],
            },
            "state": "COMPLETED" if manifest["run_state"] == "completed" else "PARTIAL",
            "ci_conclusion": execution["conclusion"],
            "started_at": execution["started_at"],
            "completed_at": execution["completed_at"],
            "result_digest": manifest["observation"]["digest"],
            "metrics": [self.metric(5)],
            "conclusion": self.conclusion(documents["5-assessment"]),
            "evidence": [
                manifest["manifest_digest"],
                documents["5-assessment"]["assessment_digest"],
            ],
        }

    @staticmethod
    def metric(heads: int) -> dict[str, str]:
        return {"metric": "share of heads", "unit": "share", "value": str(heads / 8)}

    @staticmethod
    def conclusion(assessment: dict[str, Any]) -> str | None:
        outcome = assessment["outcome"]
        return None if outcome == "NOT_EVALUABLE" else str(outcome)

    def attempt(
        self, source: dict[str, Any], name: str, heads: int
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        pair, tosses = attempts.Pair(name), [attempts.digest(f"tosses of {name}")]
        pair.source = source
        for item in (pair.request, pair.attempt):
            item["study"] = STUDY
            item["data"] |= {"inputs": tosses, "seeds": []}
        cases = copy.deepcopy(source["cases"]) | {"completed": 8, "missing": [], "failed": 0}
        pair.attempt["cases"] = cases
        pair.request["cases"] = {"ledger_digest": cases["ledger_digest"], "planned": 8}
        pair.request["tolerances"] = [
            {"metric": "share of heads", "unit": "share", "kind": "absolute", "limit": "0.125"}
        ]
        pair.attempt["metrics"] = [self.metric(heads)]
        plan = attempts.digest("unused")
        assessment = assess(self.analysis(heads, plan))
        pair.attempt["conclusion"] = self.conclusion(assessment)
        pair.attempt["evidence"].append(assessment["assessment_digest"])
        pair.seal()
        assert pair.authorization is not None
        assert record_digest("request", pair.request) == pair.attempt["request_digest"]
        return pair.request, pair.authorization, pair.attempt


def fixture() -> dict[str, bytes]:
    return {f"{name}.json": pretty(value).encode() for name, value in Chain().build().items()}


if __name__ == "__main__":
    oc_testing.write_tree(FIXTURE, fixture())
