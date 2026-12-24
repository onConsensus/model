import unittest
from enum import StrEnum

from oc.core import interfaces
from oc.core.errors import REASON_PATTERN, Reason
from oc.core.extensions import Command, Extension, Tool, _check, extensions, known_tools
from oc_testing import Case, run_cli


class Extensions(Case):
    def test_installed_extensions_are_consistent(self) -> None:
        found = extensions()
        self.assertIn("core", [extension.area for extension in found])
        codes = [reason.value for reason in Reason]
        for extension in found:
            codes += [reason.value for reason in extension.reasons or ()]
        self.assertEqual(len(codes), len(set(codes)))
        for code in codes:
            self.assertRegex(code, REASON_PATTERN)

    def test_no_tool_can_publish_or_approve(self) -> None:
        for tool in known_tools().values():
            self.assertIn(tool.effect, {"read", "scratch", "propose"})
        bad = Extension("demo", tools=(Tool("demo.merge", "publish", "x"),))
        self.assertReason(Reason.EXTENSION_INVALID, _check, "demo", bad)

    def test_malformed_extensions_are_refused(self) -> None:
        class Unprefixed(StrEnum):
            FAILED = "FAILED"

        class Misnamed(StrEnum):
            DEMO_A = "DEMO_B"

        for bad in (
            None,
            Extension("other"),
            Extension("demo", tools=(Tool("Demo Tool", "read", "x"),)),
            Extension("demo", reasons=Unprefixed),
            Extension("demo", reasons=Misnamed),
        ):
            self.assertReason(Reason.EXTENSION_INVALID, _check, "demo", bad)
        good = Command("demo", "help", lambda parser: None, lambda args: 0)
        self.assertEqual(_check("demo", Extension("demo", commands=(good,))).area, "demo")

    def test_info(self) -> None:
        code, output = run_cli("info")
        self.assertEqual(code, 0)
        self.assertIn("v1/core/task.schema.json", output["contracts"])

    def test_rights_actions_match_the_contract(self) -> None:
        from oc.core.schema import load_schema

        rule = load_schema("v1/core/policy_snapshot.schema.json")["properties"]["rules"]["items"]
        self.assertEqual(
            rule["properties"]["action"]["enum"], [action.value for action in interfaces.Action]
        )


if __name__ == "__main__":
    unittest.main()
