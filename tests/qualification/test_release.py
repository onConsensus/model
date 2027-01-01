import unittest
from typing import Any
from unittest.mock import patch

from evaluation import bundles as evaluation_bundles
from oc.core.canonical import pretty
from oc.evaluation.criteria import load_criteria
from oc.evaluation.suite import Suite
from oc.evaluation.taxonomy import FAMILIES
from oc.qualification.documents import seal, suite_plan
from oc.qualification.reasons import QualificationReason as R
from oc.qualification.release import freeze, handoff, readiness
from oc_testing import Case, read_tree, run_cli, write_tree
from qualification.bundles import IMPLEMENTERS, NOW, ROOT, build, components, name, release, stale


def frozen(ready: dict[str, Any], **changes: Any) -> dict[str, Any]:
    members: dict[str, Any] = {
        "candidate_id": "synthetic-candidate", "frozen_on": NOW, "components": components(),
        "sealed_suite_digest": name("suite"), "implementers": IMPLEMENTERS,
    }  # fmt: skip
    return freeze(ready, **members | changes)


class Readiness(Case):
    def area(self, document: dict[str, Any]) -> dict[str, Any]:
        found = readiness(document)
        self.assertEqual(found["outcome"], "NOT_READY")
        self.assertReason(R.QUALIFICATION_NOT_READY, frozen, found)
        first: dict[str, Any] = found["areas"][0]
        return first

    def test_complete_release(self) -> None:
        found = readiness(release())
        self.assertEqual(found["outcome"], "READY")
        self.assertEqual(pretty(found), pretty(readiness(release())))

    def test_committed_fixtures(self) -> None:
        self.assertEqual(read_tree(ROOT), build())
        found = readiness(stale())
        self.assertEqual(
            [a["area"] for a in found["areas"] if a["reason_codes"]], ["claims", "index"]
        )

    def test_only_success_on_the_exact_revision_counts(self) -> None:
        for change, code in (
            ({"conclusion": "failure"}, R.QUALIFICATION_CHECK_FAILED),
            ({"conclusion": "skipped"}, R.QUALIFICATION_CHECK_MISSING),
            ({"conclusion": "neutral"}, R.QUALIFICATION_CHECK_MISSING),
            ({"status": "in_progress", "conclusion": None}, R.QUALIFICATION_CHECK_MISSING),
            ({"revision": f"git:{99:040x}"}, R.QUALIFICATION_CHECK_MISSING),
            ({"name": "Another check"}, R.QUALIFICATION_CHECK_MISSING),
        ):
            document = release()
            document["check_runs"][0].update(change)
            area = self.area(document)
            self.assertEqual((area["reason_codes"], area["missing_checks"]), ([code], ["Tests"]))

    def test_missing_interface_and_unpublished_area(self) -> None:
        document = release()
        document["areas"][0]["published_interfaces"] = []
        area = self.area(document)
        self.assertEqual(area["missing_interfaces"], ["claims/result"])
        document = release()
        document["areas"][0]["revision"] = None
        self.assertIn(R.QUALIFICATION_NOT_PUBLISHED, self.area(document)["reason_codes"])

    def test_open_defects_and_areas_nobody_reviewed(self) -> None:
        for found, code in (
            (["A dispute is dropped"], R.QUALIFICATION_DEFECT_OPEN),
            (None, R.QUALIFICATION_NOT_REVIEWED),
        ):
            document = release()
            document["areas"][0]["open_defects"] = found
            self.assertEqual(self.area(document)["reason_codes"], [code])

    def test_an_area_left_out_is_not_ready(self) -> None:
        document = release()
        gone = document["areas"].pop()
        found = readiness(document)
        self.assertEqual(found["outcome"], "NOT_READY")
        self.assertEqual(found["uncovered_issues"], gone["issues"])
        self.assertEqual({area["outcome"] for area in found["areas"]}, {"READY"})
        suite = Suite.load(evaluation_bundles.ROOT)
        package = handoff(found, None, suite, load_criteria("qualification"))
        self.assertIn(R.QUALIFICATION_NOT_PUBLISHED, package["open_items"])

    def test_empty_self_sealed_readiness_cannot_freeze(self) -> None:
        ready = readiness(release())
        forged = seal("readiness", {k: v for k, v in ready.items() if k != "readiness_digest"}
                      | {"areas": []})  # fmt: skip
        self.assertReason(R.QUALIFICATION_NOT_READY, frozen, forged)

    def test_freeze_needs_the_current_scorer(self) -> None:
        old = components() | {"scorer": name("old scorer")}
        self.assertReason(
            R.QUALIFICATION_CANDIDATE_CHANGED, frozen, readiness(release()), components=old
        )


class Handoff(Case):
    def test_it_is_always_pending(self) -> None:
        suite = Suite.load(evaluation_bundles.ROOT)
        criteria, ready = load_criteria("qualification"), readiness(release())
        package = handoff(ready, frozen(ready), suite, criteria)
        self.assertEqual(package["status"], "PENDING_INDEPENDENT_QUALIFICATION")
        self.assertIn(R.QUALIFICATION_EVALUATOR_MISSING, package["open_items"])
        self.assertNotIn(R.QUALIFICATION_NO_FREEZE, package["open_items"])
        self.assertIn(
            R.QUALIFICATION_NO_FREEZE, handoff(ready, None, suite, criteria)["open_items"]
        )
        document = release()
        document["areas"][0]["published_interfaces"].append("claims/more")
        self.assertReason(
            R.QUALIFICATION_CANDIDATE_CHANGED,
            handoff, readiness(document), frozen(ready), suite, criteria,
        )  # fmt: skip

    def test_plan_matches_the_criteria(self) -> None:
        plan, criteria = suite_plan(), load_criteria("qualification")
        self.assertEqual(set(plan["families"]), set(FAMILIES))
        self.assertGreaterEqual(
            sum(f["cases"] for f in plan["families"].values()), criteria["min_cases"]
        )
        for family in plan["families"].values():
            self.assertGreaterEqual(family["cases"], criteria["min_cases_per_family"])
            self.assertEqual(sum(family["task_types"].values()), family["cases"])
            share = family["refusals"] * 1_000_000 // family["cases"]
            bounds = criteria["refusal_share_ppm"]
            self.assertTrue(bounds["min"] <= share <= bounds["max"])

    def test_command_line(self) -> None:
        root = self.tempdir()
        ready = readiness(release())
        write_tree(
            root,
            {
                "release.json": pretty(release()).encode(),
                "freeze.json": pretty(frozen(ready)).encode(),
            },
        )
        code, _ = run_cli("qualification", "readiness", str(root / "release.json"))
        self.assertEqual(code, 0)
        code, output = run_cli(
            "qualification", "handoff", str(root / "release.json"),
            "--suite", str(evaluation_bundles.ROOT), "--freeze", str(root / "freeze.json"),
        )  # fmt: skip
        self.assertEqual((code, output["status"]), (4, "PENDING_INDEPENDENT_QUALIFICATION"))
        code, output = run_cli("qualification", "review", str(root / "freeze.json"), "--as-of", NOW)
        self.assertEqual((code, output["outcome"]), (4, "PENDING"))
        passed = [c["check"] for c in output["checks"] if c["outcome"] != "UNKNOWN"]
        self.assertEqual(passed, ["targets.programme"])

    def test_handoff_refuses_private_split_before_opening_cases(self) -> None:
        root = self.tempdir()
        write_tree(root, {
            "release.json": pretty(release()).encode(),
            "suite.json": b'{"split":"qualification"}',
        })  # fmt: skip
        with patch.object(Suite, "load") as opened:
            code, output = run_cli(
                "qualification", "handoff", str(root / "release.json"), "--suite", str(root)
            )
        opened.assert_not_called()
        self.assertEqual((code, output["error"]["code"]), (3, R.QUALIFICATION_PRIVATE_INPUT))

    def test_freeze_command_binds_supplied_components(self) -> None:
        root = self.tempdir()
        data = components() | {"protocol": name("synthetic protocol")}
        write_tree(root, {
            "release.json": pretty(release()).encode(),
            "components.json": pretty(data).encode(),
        })  # fmt: skip
        args = (
            "qualification", "freeze", str(root / "release.json"),
            "--candidate-id", "synthetic-candidate", "--components", str(root / "components.json"),
            "--sealed-suite-digest", name("suite"), "--frozen-on", NOW,
            "--implementer", IMPLEMENTERS[0], "--implementer", IMPLEMENTERS[1],
        )  # fmt: skip
        code, result = run_cli(*args)
        self.assertEqual((code, result["components"]), (0, data))
        self.assertEqual(run_cli(*args), (code, result))


if __name__ == "__main__":
    unittest.main()
