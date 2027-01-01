"""Synthetic computational evidence and preregistered comparisons."""

from __future__ import annotations

from typing import Any

from manifest import archive
from manifest.test_manifest import AS_OF
from oc.core.canonical import digest_object
from oc.core.offline import SnapshotPolicy
from oc.manifest.dossier import compare_artifacts, dossier
from oc.manifest.manifest import RightsContext, build_manifest
from oc.manifest.package import read_package
from oc.manifest.records import DirectoryFiles
from oc.manifest.runs import read_ledger, read_run
from oc_testing import Case, run_cli, write_tree

CONDITIONS = {
    "os": "Linux-fixture",
    "architecture": "x86_64",
    "cpu_count": 4,
    "memory_bytes": 4 * 1024**3,
    "locale": "C",
    "timezone": "UTC",
}
IMAGE = "sha256:" + "8" * 64
COMPILERS = {"go": "1.27.4"}


def synthetic() -> tuple[archive.Site, dict[str, Any]]:
    site = archive.Site()
    locks = {
        path: "sha256:" + archive.sha(value)
        for path, value in site.study_files().items()
        if path.endswith(("go.mod", "go.sum"))
    }
    site.protocol["reproducibility"] = {
        "workflow": "stochastic",
        "seed_policy": {"kind": "recorded", "commit": archive.REGISTERED, "reuse": "unique"},
        "expected_cases": [row["case_id"] for row in archive.ledger_rows()],
        "allow_censored": False,
        "compilers": COMPILERS.copy(),
        "operating_conditions": CONDITIONS.copy(),
        "lockfiles": locks,
        "runner_image_digest": IMAGE,
        "semantic_checks": [
            {"pointer": "/heads", "absolute_tolerance": None},
            {"pointer": "/share", "absolute_tolerance": "0.001"},
        ],
    }
    site.receipt_changes.update(
        {
            "compilers": COMPILERS.copy(),
            "operating_conditions": CONDITIONS.copy(),
            "runner_image": {"os": "ubuntu24", "version": "20260101.1", "sha256": IMAGE[7:]},
        }
    )
    environment = archive.environment() | {
        "operating_conditions": CONDITIONS.copy(),
        "compilers": COMPILERS.copy(),
        "runner_image_digest": IMAGE,
        "staged_lockfiles": locks,
    }
    return site, environment


class Dossier(Case):
    def build(
        self, site: archive.Site, ledger: bytes | None, run: bytes | None = None
    ) -> dict[str, Any]:
        self.root = self.tempdir()
        write_tree(self.root, site.files())
        source = DirectoryFiles(self.root)
        policy = SnapshotPolicy(archive.policy())
        return build_manifest(
            source,
            read_package(source, site.package),
            archive.STUDY,
            run=read_run(run or archive.run_record(), "run.json"),
            ledger=read_ledger(ledger, "cases.jsonl") if ledger is not None else None,
            rights=RightsContext(policy, policy.revision, AS_OF),
            include_provenance=True,
        )

    def test_exact_environment_and_workflow_controls(self) -> None:
        site, environment = synthetic()
        ledger = archive.jsonl(archive.ledger_rows())
        manifest = self.build(site, ledger)
        report = dossier(manifest, environment)
        self.assertEqual(report, dossier(self.build(site, ledger), environment))
        self.assertEqual(report["replay"]["workflow"], "stochastic")
        self.assertEqual(report["replay"]["status"], "READY")
        self.assertEqual(report["readiness"]["score_basis_points"], 10000)
        self.assertEqual(manifest["provenance"]["coverage"]["expected"], 8)
        self.assertTrue(manifest["provenance"]["lockfiles"])
        wrong = environment | {"operating_conditions": CONDITIONS | {"timezone": "Mars"}}
        plan = dossier(manifest, wrong)["replay"]
        self.assertEqual(plan["status"], "BLOCKED")
        self.assertFalse(plan["authorizes_execution"])
        self.assertIn(
            ("condition", "timezone", "UNMET"),
            {(p["kind"], p["name"], p["state"]) for p in plan["prerequisites"]},
        )
        wrong_runtime = environment | {"tools": environment["tools"] | {"go": "go1.27.4rc1"}}
        self.assertEqual(dossier(manifest, wrong_runtime)["replay"]["status"], "BLOCKED")
        site.receipt_changes["compilers"] = {"go": "1.27.5"}
        failed = dossier(self.build(site, ledger), environment)
        self.assertEqual(failed["manifest"]["verdict"], "FAIL")

    def test_missing_replaced_and_interrupted_cases(self) -> None:
        site, environment = synthetic()
        rows = archive.ledger_rows()
        data = archive.jsonl(rows)
        cases = [
            (None, "unknown", "UNKNOWN", "MANIFEST_PROVENANCE_MISSING"),
            (data[:-1], "partial", "FAIL", "MANIFEST_LEDGER_INTERRUPTED"),
            (archive.jsonl(rows[:-1]), "partial", "FAIL", "MANIFEST_LEDGER_INCOMPLETE"),
            (archive.jsonl([rows[0] | {"case_id": "unregistered"}, *rows[1:]]),
             "partial", "FAIL", "MANIFEST_LEDGER_INCOMPLETE"),
            (archive.jsonl([rows[0] | {"status": "censored"}, *rows[1:]]),
             "inconclusive", "UNKNOWN", "MANIFEST_CASE_INCONCLUSIVE"),
            (archive.jsonl([rows[0] | {"status": "failed", "output_sha256": None, "failure": {}},
                            *rows[1:]]), "partial", "FAIL", "MANIFEST_LEDGER_INCOMPLETE"),
        ]  # fmt: skip
        for ledger, state, verdict, reason in cases:
            with self.subTest(state=state, reason=reason):
                manifest = self.build(site, ledger)
                self.assertEqual((manifest["run_state"], manifest["verdict"]), (state, verdict))
                self.assertIn(reason, {finding["code"] for finding in manifest["findings"]})
                self.assertEqual(dossier(manifest, environment)["replay"]["status"], "BLOCKED")
        timed_out = archive.run_record(archive.attempt(conclusion="timed_out"))
        self.assertEqual(self.build(site, data, timed_out)["run_state"], "partial")
        site.receipt_changes["completed_at"] = "2026-01-11T00:00:00Z"
        self.assertIn(
            "MANIFEST_RUN_MISMATCH",
            {item["code"] for item in self.build(site, data)["findings"]},
        )

    def test_seed_validation_and_seedless_deterministic_plan(self) -> None:
        site, environment = synthetic()
        rows = archive.ledger_rows()
        original = rows[0]["seed"]
        for invalid in (False, "-2", "00", "1.5", rows[1]["seed"], None):
            rows[0]["seed"] = invalid
            manifest = self.build(site, archive.jsonl(rows))
            self.assertIn("MANIFEST_SEED_INVALID", {item["code"] for item in manifest["findings"]})
        rows[0]["seed"] = original
        policy = site.protocol["reproducibility"]
        policy["workflow"] = "deterministic"
        policy["seed_policy"] = {"kind": "none", "commit": None, "reuse": "unique"}
        site.result.pop("seed_commit")
        data = archive.jsonl([row | {"seed": None} for row in rows])
        self.assertEqual(dossier(self.build(site, data), environment)["replay"]["status"], "READY")
        policy["workflow"] = "stochastic"
        self.assertEqual(self.build(site, data)["verdict"], "FAIL")

    def test_byte_and_semantic_results_remain_distinct(self) -> None:
        site, _ = synthetic()
        manifest = self.build(site, archive.jsonl(archive.ledger_rows()))
        baseline = archive.pretty(site.result)
        candidate = baseline.replace(b"0.625", b"0.626")
        report = compare_artifacts(manifest, baseline, candidate)
        self.assertEqual((report["exact_bytes"], report["semantic"]), ("FAIL", "PASS"))
        self.assertEqual(compare_artifacts(manifest, baseline, baseline)["exact_bytes"], "PASS")
        for raw, outcome in (
            (baseline.replace(b"0.625", b"0.62600000000001"), "FAIL"),
            (baseline.replace(b"0.625", b"true"), "UNKNOWN"),
            (b'{"heads":5,"heads":5}', "UNKNOWN"),
            (b'{"heads":5,"share":1e999999}', "UNKNOWN"),
        ):
            self.assertEqual(compare_artifacts(manifest, baseline, raw)["semantic"], outcome)
        refused = compare_artifacts(manifest, candidate, candidate)
        self.assertEqual((refused["archive_binding"], refused["semantic"]), ("FAIL", "UNKNOWN"))
        self.assertEqual(report, compare_artifacts(manifest, baseline, candidate))

    def test_cli_builds_replayable_dossier_and_compare_receipt(self) -> None:
        site, environment = synthetic()
        manifest = self.build(site, archive.jsonl(archive.ledger_rows()))
        path = self.tempdir()
        write_tree(
            path,
            {
                "policy.json": archive.pretty(archive.policy()),
                "environment.json": archive.pretty(environment),
                "manifest.json": archive.pretty(manifest),
                "result.json": archive.pretty(site.result),
            },
        )
        argv = (
            "evidence",
            "manifest",
            str(self.root),
            site.package,
            "--study",
            archive.STUDY,
            "--policy",
            str(path / "policy.json"),
            "--as-of",
            AS_OF,
            "--run-record",
            archive.RECORD,
            "--ledger",
            archive.LEDGER,
            "--dossier",
            "--environment",
            str(path / "environment.json"),
        )
        code, report = run_cli(*argv)
        self.assertEqual(code, 0)
        self.assertEqual((code, report), run_cli(*argv))
        body = {key: value for key, value in report.items() if key != "dossier_digest"}
        self.assertEqual(report["dossier_digest"], digest_object("manifest.dossier", body))
        self.assertEqual(
            run_cli(
                "evidence-compare",
                str(path / "manifest.json"),
                str(path / "result.json"),
                str(path / "result.json"),
            )[0],
            0,
        )

    def test_invalid_output_keeps_readable_row_for_downstream_diagnostics(self) -> None:
        row = archive.ledger_rows()[0] | {"output_sha256": "aa", "attempt": None}
        ledger = read_ledger(archive.jsonl([row]), "synthetic ledger")
        self.assertEqual(ledger.rows, (row,))
        self.assertIn("MANIFEST_LEDGER_INVALID", ledger.findings.codes)
        self.assertEqual(ledger.findings.verdict, "FAIL")

    def test_strict_manifest_requires_exact_selection_of_protocol_copy(self) -> None:
        site, _ = synthetic()
        site.extra_inputs[f"methodology/{archive.STUDY}/protocol/v2.json"] = archive.pretty(
            site.protocol | {"version": 2}
        )
        ledger = archive.jsonl(archive.ledger_rows())
        first = self.build(site, ledger)
        self.assertIn("MANIFEST_PROTOCOL_AMBIGUOUS", {item["code"] for item in first["findings"]})
        path = f"methodology/{archive.STUDY}/protocol/v1.json"
        selected = {"path": path, "sha256": archive.sha(site.study_files()[path])}
        site.receipt_changes["protocols"] = {archive.STUDY: selected}
        chosen = self.build(site, ledger)
        self.assertEqual((chosen["verdict"], chosen["protocol"]["version"]), ("PASS", 1))
        selected["sha256"] = "0" * 64
        self.assertEqual(self.build(site, ledger)["verdict"], "FAIL")
