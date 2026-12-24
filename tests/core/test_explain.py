import subprocess
import sys
import unittest
from collections.abc import Callable
from typing import Any

from core import bundles
from oc.core.contracts import Receipt
from oc_testing import FIXTURES, ROOT, Case, run_cli, write_tree


class Explain(Case):
    def explain(
        self,
        edit: Callable[[dict[str, Any]], object] = lambda parts: None,
        after: Callable[[dict[str, bytes]], object] = lambda files: None,
    ) -> tuple[int, dict[str, Any]]:
        """Edit the supported bundle, rebind its digests, tamper, then explain it."""
        parts = bundles.documents()
        edit(parts)
        files = bundles.build(parts)
        after(files)
        root = self.tempdir()
        write_tree(root, files)
        code, output = run_cli("explain", str(root))
        if "receipt_digest" in output:
            Receipt.from_dict(output)
        return code, output

    def assertStopped(
        self, result: tuple[int, dict[str, Any]], status: str, code: str
    ) -> dict[str, Any]:
        exit_code, output = result
        self.assertEqual(output["status"], status)
        self.assertEqual(exit_code, {"NO_DECISION": 4, "DENIED": 5}[status])
        self.assertIn(code, [item["code"] for item in output["unknowns"]])
        self.assertEqual(output["assertions"], [])
        return output

    def test_supported_claim(self) -> None:
        code, output = self.explain()
        self.assertEqual((code, output["status"]), (0, "ANSWERED"))
        self.assertEqual([a["basis"] for a in output["assertions"]], ["STATED", "MEASURED"])
        not_established = [
            u["subject"] for u in output["unknowns"] if u["code"] == "BASIS_NOT_ESTABLISHED"
        ]
        self.assertEqual(
            not_established, ["INFERRED", "REPRODUCED", "HUMAN_APPROVED", "READER_VISIBLE"]
        )
        self.assertEqual(output["next_human_action"]["action"], "REVIEW_ASSERTIONS")

    def test_replay_is_byte_identical(self) -> None:
        for name, expected in (("supported", 0), ("stale", 4), ("disputed", 4)):
            command = [sys.executable, "-m", "oc", "explain", str(FIXTURES / "core" / name)]
            runs = [
                subprocess.run(command, env={"PYTHONPATH": str(ROOT / "src")}, capture_output=True)
                for _ in range(2)
            ]
            self.assertEqual([run.returncode for run in runs], [expected] * 2, runs[0].stderr)
            self.assertEqual(runs[0].stdout, runs[1].stdout)

    def test_claim_states(self) -> None:
        def set_claim(**members: Any) -> Callable[[dict[str, Any]], object]:
            return lambda parts: parts["claims"]["claims"][0].update(members)

        # Validity ends at the stated moment, not after it.
        cases = [
            (set_claim(state="disputed"), "CLAIM_DISPUTED"),
            (set_claim(state="withdrawn"), "CLAIM_WITHDRAWN"),
            (set_claim(valid_until=bundles.AS_OF), "EVIDENCE_STALE"),
            (set_claim(claim_id="another"), "CLAIM_UNKNOWN"),
            (set_claim(support=[]), "EVIDENCE_MISSING"),
        ]
        for edit, code in cases:
            with self.subTest(code=code):
                self.assertStopped(self.explain(edit), "NO_DECISION", code)

    def test_changed_or_missing_source(self) -> None:
        name = "sources/notes.md"
        changed = self.explain(after=lambda files: files.update({name: files[name] + b"x"}))
        output = self.assertStopped(changed, "NO_DECISION", "DIGEST_MISMATCH")
        self.assertNotIn("notes", [ref["source_id"] for ref in output["evidence_refs"]])
        missing = self.explain(after=lambda files: files.pop(name))
        self.assertStopped(missing, "NO_DECISION", "SOURCE_MISSING")

    def test_moved_lines(self) -> None:
        def edit(parts: dict[str, Any]) -> None:
            parts["files"]["sources/notes.md"] = b"new first line\n" + bundles.NOTES

        self.assertStopped(self.explain(edit), "NO_DECISION", "LOCATOR_INVALID")

    def test_rights(self) -> None:
        def rule(index: int, **members: Any) -> Callable[[dict[str, Any]], object]:
            return lambda parts: parts["policy"]["rules"][index].update(members)

        cases = [
            (rule(1, result="DENY"), "DENIED", "RIGHTS_DENIED"),
            (rule(0, result="DENY"), "DENIED", "RIGHTS_DENIED"),
            (rule(1, expires=bundles.AS_OF), "NO_DECISION", "RIGHTS_UNKNOWN"),
            # Permission to index is not permission to retrieve.
            (rule(1, action="index"), "NO_DECISION", "RIGHTS_UNKNOWN"),
            (lambda parts: parts["policy"]["rules"].clear(), "NO_DECISION", "RIGHTS_UNKNOWN"),
        ]
        for edit, status, code in cases:
            with self.subTest(status=status, code=code):
                self.assertStopped(self.explain(edit), status, code)

    def test_denied_source_is_never_opened_or_shown(self) -> None:
        def edit(parts: dict[str, Any]) -> None:
            parts["policy"]["rules"][0]["result"] = "DENY"

        # The claim record is absent. If it were opened, the code would be SOURCE_MISSING.
        code, output = self.explain(edit, lambda files: files.pop("claims.json"))
        self.assertEqual([u["code"] for u in output["unknowns"]], ["RIGHTS_DENIED"])
        self.assertNotIn("leader", str(output["assertions"]) + str(output["unknowns"]))

    def test_policy_changed_after_the_task_was_written(self) -> None:
        def swap(files: dict[str, bytes]) -> None:
            files["policy.json"] = files["policy.json"].replace(b"2027-01-01", b"2028-01-01")

        self.assertStopped(self.explain(after=swap), "NO_DECISION", "POLICY_REVISION_MISMATCH")

    def test_basis_needs_the_right_kind_of_source(self) -> None:
        for basis in ("REPRODUCED", "HUMAN_APPROVED", "READER_VISIBLE", "MEASURED"):

            def edit(parts: dict[str, Any], basis: str = basis) -> None:
                parts["claims"]["claims"][0]["support"][0]["basis"] = basis

            with self.subTest(basis=basis):
                self.assertStopped(self.explain(edit), "NO_DECISION", "AUTHORITY_UNPROVEN")

    def test_support_outside_the_task(self) -> None:
        def edit(parts: dict[str, Any]) -> None:
            parts["claims"]["claims"][0]["support"][0]["source_id"] = "elsewhere"

        self.assertStopped(self.explain(edit), "NO_DECISION", "UNKNOWN_SOURCE")

    def test_budget(self) -> None:
        def edit(parts: dict[str, Any]) -> None:
            parts["task"]["budget"]["max_tool_calls"] = 0

        output = self.assertStopped(self.explain(edit), "NO_DECISION", "BUDGET_EXCEEDED")
        self.assertEqual(output["evidence_refs"], [])

    def test_wrong_project_record(self) -> None:
        def edit(parts: dict[str, Any]) -> None:
            parts["claims"]["project"] = "another"

        self.assertStopped(self.explain(edit), "NO_DECISION", "PROJECT_MISMATCH")

    def test_two_records_define_the_claim(self) -> None:
        def edit(parts: dict[str, Any]) -> None:
            parts["claims"]["claims"] *= 2

        self.assertStopped(self.explain(edit), "NO_DECISION", "DUPLICATE_ID")

    def test_refused_requests(self) -> None:
        def edit(parts: dict[str, Any]) -> None:
            parts["task"]["subject"]["kind"] = "run"

        code, output = self.explain(edit)
        self.assertEqual((code, output["error"]["code"]), (3, "SCHEMA_INVALID"))


if __name__ == "__main__":
    unittest.main()
