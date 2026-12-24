"""Replay plans and the command line, checked against the committed fixture."""

from __future__ import annotations

import json
from typing import Any

import oc_testing
from manifest import archive
from manifest.test_manifest import ManifestCase
from oc.core.extensions import known_tools
from oc.manifest.replay import replay_plan

FIXTURE, ROOT = archive.FIXTURE, str(archive.FIXTURE / "root")
MANIFEST = (
    "evidence",
    "manifest",
    ROOT,
    archive.PACKAGE,
    "--study",
    archive.STUDY,
    "--run-record",
    archive.RECORD,
    "--ledger",
    archive.LEDGER,
)
RIGHTS = ("--policy", str(FIXTURE / "policy.json"), "--as-of", "2026-02-01T00:00:00Z")


class ReplayTest(ManifestCase):
    def plan(self, **changes: Any) -> dict[str, Any]:
        environment = archive.environment()
        for key, value in changes.items():
            if value is None:
                del environment[key]
            else:
                environment[key] = value
        return replay_plan(self.build(), environment)

    def open_items(self, plan: dict[str, Any]) -> set[tuple[str, str]]:
        return {(i["name"], i["state"]) for i in plan["prerequisites"] if i["state"] != "MET"}

    def test_ready_plan_authorizes_nothing(self) -> None:
        plan = self.plan()
        self.assertEqual((plan["status"], self.open_items(plan)), ("READY", set()))
        self.assertIs(plan["authorizes_execution"], False)
        self.assertIs(plan["downloads_allowed"], False)
        self.assertIs(plan["interpretation"]["independent_reproduction"], False)
        self.assertEqual(plan["resources"]["max_runner_minutes"], 10)
        self.assertIn("--offline", plan["command"]["argv"])
        self.assertEqual(plan, self.plan())

    def test_blocked_plans_say_why(self) -> None:
        dice = "example.invalid/dice@v1.0.0"
        wrong = [{"path": "example.invalid/dice", "version": "v1.0.0", "sum": "h1:other="}]
        for changes, item in (
            ({"tools": {"git": "2", "python": "3.12.12"}}, ("go", "UNMET")),
            ({"tools": {"git": "2", "python": "3.13.0", "go": "1.27.4"}}, ("python", "UNMET")),
            ({"staged_modules": []}, (dice, "UNMET")),
            ({"staged_modules": wrong}, (dice, "UNMET")),
            ({"staged_modules": None}, (dice, "UNKNOWN")),
            ({"network": "available"}, ("network", "UNMET")),
            ({"available_bytes": 10}, ("temporary directory", "UNMET")),
        ):
            with self.subTest(item):
                plan = self.plan(**changes)
                self.assertEqual((plan["status"], self.open_items(plan)), ("BLOCKED", {item}))

    def test_nothing_known_about_the_machine(self) -> None:
        plan = replay_plan(self.build())
        self.assertEqual(plan["status"], "BLOCKED")
        self.assertEqual({state for _, state in self.open_items(plan)}, {"UNKNOWN"})

    def test_unsettled_rights_and_missing_input_block(self) -> None:
        plan = replay_plan(self.build(rights=False), archive.environment())
        self.assertEqual({state for _, state in self.open_items(plan)}, {"UNKNOWN"})
        missing = self.build(changes={archive.MODULE_ZIP: None})
        plan = replay_plan(missing, archive.environment())
        self.assertIn((archive.MODULE_ZIP, "UNMET"), self.open_items(plan))
        self.assertIn("MANIFEST_PACKAGE_REJECTED", {i["code"] for i in plan["findings"]})

    def test_changed_manifest_is_refused(self) -> None:
        manifest = self.build() | {"run_state": "failed"}
        self.assertReason("DIGEST_MISMATCH", replay_plan, manifest)


class CommandTest(oc_testing.Case):
    def test_fixture_matches_its_generator(self) -> None:
        self.assertEqual(oc_testing.read_tree(FIXTURE), archive.fixture())

    def test_commands(self) -> None:
        self.assertEqual(oc_testing.run_cli("evidence", "verify", ROOT, archive.PACKAGE)[0], 0)
        self.assertEqual(oc_testing.run_cli("evidence", "catalog", ROOT)[0], 0)
        self.assertEqual(oc_testing.run_cli("evidence", "latest", ROOT, "--study", "other")[0], 4)
        code, manifest = oc_testing.run_cli(*MANIFEST)
        self.assertEqual((code, manifest["verdict"]), (4, "UNKNOWN"), "rights are not settled")
        code, manifest = oc_testing.run_cli(*MANIFEST, *RIGHTS)
        self.assertEqual((code, manifest["verdict"]), (0, "PASS"))
        self.assertEqual(oc_testing.run_cli(*MANIFEST, *RIGHTS)[1], manifest)

        path = self.tempdir() / "manifest.json"
        path.write_text(json.dumps(manifest))
        code, plan = oc_testing.run_cli("replay-plan", str(path))
        self.assertEqual((code, plan["status"]), (4, "BLOCKED"))
        code, plan = oc_testing.run_cli(
            "replay-plan", str(path), "--environment", str(FIXTURE / "environment.json")
        )
        self.assertEqual((code, plan["status"]), (0, "READY"))
        for contract, document in (("reproducibility", manifest), ("replay_plan", plan)):
            path.write_text(json.dumps(document))
            code, _ = oc_testing.run_cli(
                "validate", "--contract", f"manifest/{contract}", str(path)
            )
            self.assertEqual(code, 0)

    def test_denied_rights_have_their_own_exit_code(self) -> None:
        path = self.tempdir() / "policy.json"
        path.write_bytes(archive.pretty(archive.policy(archive.MODULE_ZIP)))
        code, _ = oc_testing.run_cli(*MANIFEST, "--policy", str(path), *RIGHTS[2:])
        self.assertEqual(code, 5)

    def test_tools_only_read(self) -> None:
        tools = known_tools()
        self.assertEqual({tools[n].effect for n in ("package.verify", "replay.plan")}, {"read"})
