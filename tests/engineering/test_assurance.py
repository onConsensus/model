"""Finite engineering regression and disposable repository tests."""

from __future__ import annotations

import shutil
import subprocess
from typing import Any

from engineering.assurance_fixtures import IMPORT, ROOT, files
from oc.core.canonical import digest_bytes, digest_object, load_file, pretty
from oc.engineering.benchmark import evaluate
from oc.engineering.compatibility import assess_changes
from oc.engineering.dependencies import inventory
from oc.engineering.diagnosis import diagnose, plan_patch
from oc.engineering.performance import compare_performance
from oc.engineering.program import program_graph
from oc.engineering.reasons import EngineeringReason as R
from oc.engineering.review import assess_patch, review_change
from oc.engineering.scan import StaticIndex
from oc.engineering.sources import DirectorySource, GitSource
from oc_testing import Case, run_cli


class AutomaticReview(Case):
    def index(self, body: dict[str, str], tag: str) -> StaticIndex:
        directory = self.tempdir()
        for path, text in body.items():
            dest = directory / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text)
        return StaticIndex(DirectorySource(directory, f"fixture:{tag}"))

    def test_graph_spans_language_patterns_and_literal_decoys(self) -> None:
        index = self.index(
            {
                "provider.py": "def ready():\n    return True\n",
                "consumer.py": "from provider import ready as check\n"
                "def run():\n    return check()\n"
                "def shadowed(check):\n    return check()\n"
                "def _unused():\n    return None\n",
                "worker.rs": "/*\nmod ghost;\n*/\nmod peer;\npub fn act() {}\n",
                "worker/peer.rs": "pub struct Peer;\n",
                "mod.hpp": 'const char *demo = R"(\n#include "ghost.h"\n)";\n'
                '#include "dep.h"\nnamespace Frame {}\n',
                "dep.h": "struct Device {};\n",
                "sample.rb": 'DEMO = <<~TXT\nrequire_relative "ghost"\nTXT\n'
                'require_relative "lib"\ndef run_it; end\n',
                "lib.rb": "def support; end\n",
                "go.mod": "module example.invalid/demo\n",
                "runner.go": 'package demo\nimport (\n "example.invalid/demo/pkg"\n)\n'
                'var memo = `\n"example.invalid/demo/ghost"\n`\n'
                "func Turn() {}\n",
                "pkg/peer.go": "package pkg\n",
                "types.ts": "const fixture = `\nexport interface Ghost {}\n`;\n"
                'export interface Box {}\nimport {thing} from "./peer";\n',
                "peer.ts": "export const thing = 1;\n",
            },
            "language-controls",
        )
        report = program_graph(index)
        symbols = {(row["path"], row["symbol"]): row["line"] for row in report["declarations"]}
        for filename, symbol in (
            ("sample.rb", "run_it"),
            ("worker.rs", "act"),
            ("mod.hpp", "Frame"),
            ("runner.go", "Turn"),
            ("types.ts", "Box"),
            ("consumer.py", "run"),
        ):
            self.assertIn((filename, symbol), symbols)
        self.assertNotIn(("types.ts", "Ghost"), symbols)
        imports = {
            (edge["source"], edge["target"])
            for edge in report["references"]
            if edge["relation"] == "imports"
        }
        for pair in (
            ("worker.rs", "worker/peer.rs"),
            ("mod.hpp", "dep.h"),
            ("sample.rb", "lib.rb"),
            ("runner.go", "pkg/"),
            ("types.ts", "peer.ts"),
        ):
            self.assertIn(pair, imports)
        self.assertFalse(any("ghost" in edge[1] for edge in imports))
        self.assertEqual(
            [(row["caller"], row["target_symbol"]) for row in report["call_candidates"]],
            [("run", "ready")],
        )
        self.assertIn(
            "ENGINEERING_POSSIBLY_UNUSED", {row["code"] for row in report["maintenance_leads"]}
        )
        self.assertEqual(report, program_graph(index))

    def test_python_import_diagnosis_rechecks_provider_premise(self) -> None:
        index = self.index(IMPORT.tree, "python-import")
        record = IMPORT.document("python-import")
        result = diagnose(index, record)
        (failure,) = result["failures"]
        self.assertEqual((failure["family"], failure["verdict"]), ("PYTHON_IMPORT", "SUPPORTED"))
        top = failure["hypotheses"][0]
        self.assertEqual(top["path"], "consumer.py")
        self.assertEqual(top["premises"][0]["path"], "provider.py")
        self.assertFalse(plan_patch(index, result, "verify")["applied"])
        changed = self.index(IMPORT.tree | IMPORT.repair, "python-import")
        self.assertReason(R.ENGINEERING_RECORD_REVISION, plan_patch, changed, result, "verify")
        self.assertEqual(diagnose(changed, record)["failures"][0]["verdict"], "UNSUPPORTED")

    def test_schema_narrowing_and_python_reexport(self) -> None:
        base = self.index(
            {
                "a.py": 'from example import f as run\n__all__ = ["run"]\n',
                "config.schema.json": '{"type":"object"}',
            },
            "schema-base",
        )
        head = self.index(
            {
                "a.py": "from example import f as run\n__all__ = []\n",
                "config.schema.json": '{"type":"object","properties":{"label":{"type":"string"}},'
                '"additionalProperties":{"type":"integer"}}',
            },
            "schema-head",
        )
        result = assess_changes(base, head, ["a.py", "config.schema.json"])
        codes = {(row["code"], row["subject"]) for row in result["findings"]}
        self.assertIn((R.ENGINEERING_API_REMOVED, "run"), codes)
        self.assertIn((R.ENGINEERING_SCHEMA_NARROWED, "#/properties/label"), codes)
        self.assertIn((R.ENGINEERING_SCHEMA_NARROWED, "#/additionalProperties"), codes)

    def test_change_analysis_uses_both_revisions(self) -> None:
        base = self.index(
            {
                "helpers.py": "def check(): pass\n",
                "tests/test_demo.py": "from helpers import check\n",
            },
            "change-base",
        )
        head = self.index(
            {
                "tests/test_demo.py": "# synthetic moved\n",
                "src/oc/statistics/calc.py": "def stats(): pass\n",
            },
            "change-head",
        )
        result = review_change(base, head)
        self.assertIn(
            ("helpers.py", "DELETED"), {(row["path"], row["change"]) for row in result["changes"]}
        )
        self.assertEqual(result["test_plan"][0]["seen_at"], ["base", "head"])
        affected = {row["path"] for row in result["validation_risks"]}
        self.assertEqual(affected, {"src/oc/statistics/calc.py"})
        self.assertFalse(result["authorizes_execution"])

    def test_dependency_inventory_names_pins_without_returning_urls(self) -> None:
        index = self.index(
            {
                "requirements-dev.txt": "sample==1.2 --hash=sha256:" + "a" * 64 + "\nloose>=2\n",
                "package.json": '{"dependencies":{"lib":"1.0.0","preview":"https://example.invalid/x"}}',
                "package-lock.json": "{}",
                "Cargo.toml": "[dependencies]\n"
                'pack = {git="https://example.invalid/repo", branch="main"}\n',
                "Gemfile": 'gem "fixture", "= 1.2.3"\n',
                "go.mod": "module example.invalid/demo\nrequire lib.invalid/dep v1.2.0\n",
            },
            "dependency-controls",
        )
        result = inventory(index)
        observed = {
            (row["name"], row["state"])
            for item in result["manifests"]
            for row in item["observations"]
        }
        self.assertIn(("sample", "PIN_AND_HASH"), observed)
        self.assertIn(("preview", "UNPINNED"), observed)
        self.assertIn(("pack", "UNPINNED"), observed)
        self.assertIn(("fixture", "EXACT_PIN"), observed)
        self.assertNotIn("https://example.invalid", pretty(result))
        self.assertFalse(result["artifact_integrity_verified"])

    def test_graph_flags_reversed_core_dependency(self) -> None:
        index = self.index(
            {
                "src/oc/core/utility.py": "from oc.feature.worker import start\n",
                "src/oc/feature/worker.py": "def start(): pass\n",
            },
            "architecture",
        )

        self.assertIn(
            {
                "path": "src/oc/core/utility.py",
                "line": 1,
                "symbol": "src/oc/feature/worker.py",
                "code": "ENGINEERING_CORE_DEPENDS_ON_AREA",
                "priority": "HIGH",
            },
            program_graph(index)["maintenance_leads"],
        )

    def test_dynamic_test_import_is_not_a_direct_mapping(self) -> None:
        index = self.index(
            {
                "src/oc/worker.py": "def public(): pass\n",
                "test_dynamic.py": "import importlib\ndef check(name):\n"
                "    return importlib.import_module(name)\n",
            },
            "dynamic-mapping",
        )
        report = program_graph(index)
        self.assertEqual(report["test_mapping"]["eligible_python_files"], 1)
        self.assertEqual(report["test_mapping"]["mapped_python_files"], 0)
        self.assertIn(
            "ENGINEERING_NO_TEST_FOUND", {item["code"] for item in report["maintenance_leads"]}
        )


class DisposablePatch(Case):
    def test_static_regression_on_actual_disposable_git_objects(self) -> None:
        directory = self.tempdir()

        executable = shutil.which("git")
        if executable is None:
            self.skipTest("Git is unavailable")

        def git(*args: str) -> str:
            return subprocess.check_output(
                [
                    executable,
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    *args,
                ],
                cwd=directory,
                text=True,
            ).strip()

        git("init", "--quiet", "--template=")
        source = directory / "demo.py"
        source.write_text("LIMIT = 2\nraise RuntimeError('fixture code must never run')\n")
        git("add", "demo.py")
        git("commit", "--quiet", "-m", "synthetic before")
        base = StaticIndex(GitSource(directory, git("rev-parse", "HEAD")))
        source.write_text("LIMIT = 3\nraise RuntimeError('fixture code must never run')\n")
        git("commit", "--quiet", "-am", "synthetic after")
        head = StaticIndex(GitSource(directory, git("rev-parse", "HEAD")))
        ask = {
            "schema_version": "1.0",
            "base_revision": base.revision,
            "revision": head.revision,
            "allowed_paths": ["demo.py"],
            "probes": [
                {
                    "id": "limit",
                    "path": "demo.py",
                    "kind": "python_literal",
                    "selector": ["LIMIT"],
                    "expected": 3,
                    "target": True,
                },
            ],
        }
        report = assess_patch(base, head, ask)
        self.assertEqual(report["status"], "STATIC_REGRESSION_RESOLVED")
        self.assertFalse(report["executed"])
        blocked = assess_patch(base, head, ask | {"allowed_paths": ["other.py"]})
        self.assertEqual(blocked["out_of_scope"], ["demo.py"])
        self.assertEqual(blocked["status"], "NO_DECISION")
        self.assertEqual(git("status", "--short"), "")


class Measurements(Case):
    def fixture(self) -> tuple[dict[str, Any], dict[str, Any]]:
        scope = {
            "schema_version": "1.0",
            "base_revision": "fixture:before",
            "revision": "fixture:after",
            "environment": digest_bytes(b"synthetic environment"),
            "workload": digest_bytes(b"synthetic task"),
            "phase": "warm",
            "unit": "duration_us",
            "frozen_at": "2026-01-01T00:00:00Z",
            "min_pairs": 5,
            "max_slowdown_ppm": 100000,
        }
        protocol = scope | {
            "protocol_digest": digest_object("engineering.performance_protocol", scope)
        }
        rows = [
            {
                "pair": f"pair-{i}",
                "run_id": f"run-{i}-{side}",
                "side": side,
                "revision": scope["base_revision" if side == "base" else "revision"],
                "environment": scope["environment"],
                "workload": scope["workload"],
                "phase": "warm",
                "basis": "SIMULATED",
                "observed_at": "2026-02-01T00:00:00Z",
                "outcome": "OK",
                "value": 100 + i if side == "base" else 121 + i,
            }
            for i in range(5)
            for side in ("base", "head")
        ]
        return protocol, {
            "schema_version": "1.0",
            "protocol_digest": protocol["protocol_digest"],
            "observations": rows,
        }

    def test_matched_slowdown_and_incomplete_pairs(self) -> None:
        protocol, samples = self.fixture()
        result = compare_performance(protocol, samples)
        self.assertEqual(result["status"], "REGRESSION")
        self.assertEqual(result["basis"], "SIMULATED")
        self.assertEqual(result["median_paired_change"], "7/34")
        samples["observations"].pop()
        self.assertEqual(compare_performance(protocol, samples)["status"], "NO_DECISION")
        samples["observations"][0]["phase"] = "cold"
        self.assertReason(R.ENGINEERING_RECORD_INVALID, compare_performance, protocol, samples)

    def test_public_benchmark_replays(self) -> None:
        for name, expected in files().items():
            self.assertEqual((ROOT / name).read_bytes(), expected)
        suite = load_file(ROOT / "benchmark.json")
        result = evaluate(ROOT, suite)
        self.assertEqual(result, evaluate(ROOT, suite))
        self.assertEqual(result["top_cause"], {"numerator": 9, "denominator": 9})
        self.assertEqual(result["safe_patch_plan"], {"numerator": 9, "denominator": 9})
        self.assertFalse(result["patch_executed"])
        self.assertEqual(
            run_cli("engineering", "benchmark", str(ROOT), str(ROOT / "benchmark.json")),
            (0, result),
        )
