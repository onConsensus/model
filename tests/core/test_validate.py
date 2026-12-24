import subprocess
import sys
import unittest

from core import bundles
from core.test_schema import valid_task
from oc.core.canonical import pretty
from oc_testing import FIXTURES, ROOT, Case, run_cli

SUPPORTED = FIXTURES / "core" / "supported"


class Validate(Case):
    def test_committed_fixtures_are_reproducible(self) -> None:
        for name, files in bundles.committed().items():
            for path, data in files.items():
                with self.subTest(name=name, path=path):
                    self.assertEqual((FIXTURES / "core" / name / path).read_bytes(), data)

    def test_valid_task_from_a_clean_process_twice(self) -> None:
        command = [sys.executable, "-m", "oc", "validate", str(SUPPORTED / "task.json")]
        runs = [
            subprocess.run(command, env={"PYTHONPATH": str(ROOT / "src")}, capture_output=True)
            for _ in range(2)
        ]
        self.assertEqual([run.returncode for run in runs], [0, 0], runs[0].stderr)
        self.assertEqual(runs[0].stdout, runs[1].stdout)

    def test_refusal_is_structured(self) -> None:
        path = self.tempdir() / "task.json"
        path.write_text(pretty(valid_task() | {"requested_tools": ["deploy"]}))
        code, output = run_cli("validate", str(path))
        self.assertEqual((code, output["error"]["code"]), (3, "UNKNOWN_TOOL"))
        path.write_bytes(b"{")
        code, output = run_cli("validate", str(path))
        self.assertEqual((code, output["error"]["code"]), (3, "INVALID_JSON"))
        code, output = run_cli("validate", str(path.parent / "absent"))
        self.assertEqual((code, output["error"]["code"]), (3, "SOURCE_MISSING"))

    def test_other_contracts(self) -> None:
        claims = str(SUPPORTED / "claims.json")
        self.assertEqual(run_cli("validate", "--contract", "core/claim", claims)[0], 0)
        code, output = run_cli("validate", "--contract", "core/receipt", claims)
        self.assertEqual((code, output["error"]["code"]), (3, "SCHEMA_INVALID"))
        code, output = run_cli("validate", "--contract", "core/nope", claims)
        self.assertEqual((code, output["error"]["code"]), (3, "UNKNOWN_CONTRACT"))


if __name__ == "__main__":
    unittest.main()
