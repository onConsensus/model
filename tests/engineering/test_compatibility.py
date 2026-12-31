"""Synthetic language adapters, API comparisons and workflow pin assessments."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from oc.engineering.compatibility import assess_changes
from oc.engineering.impact import analyze
from oc.engineering.ruby_ast import parse_symbols, recorded_symbols
from oc.engineering.scan import StaticIndex
from oc.engineering.sources import DirectorySource
from oc.index.site import SiteIndex
from oc_testing import Case, run_cli, write_tree


def index_at(root: Path, name: str, files: dict[str, str]) -> StaticIndex:
    write_tree(root, {path: text.encode() for path, text in files.items()})
    return StaticIndex(DirectorySource(root, f"fixture:{name}"))


class Languages(Case):
    def test_expanded_languages_and_config_relationships(self) -> None:
        files = {
            "Cargo.toml": "[package]\nname = 'synthetic'\n",
            "src/lib.rs": "// mod absent;\npub mod tool;\npub fn process() {}\n",
            "src/tool.rs": "pub struct Tool;\n",
            "native/engine.cpp": '#include "engine.hpp"\nclass Worker {};\n',
            "native/engine.hpp": "class Config {};\n",
            "native/CMakeLists.txt": "add_library(engine engine.cpp)\n",
            "ui/tsconfig.json": "{}\n",
            "ui/view.ts": 'import { run } from "./logic";\nexport function render() {}\n',
            "ui/logic.ts": "export function run() {}\n",
            "public/view.html": '<link href="../ui/base.css" rel="stylesheet">\n',
            "ui/base.css": '@import "tokens.css";\n',
            "ui/tokens.css": "body { color: black; }\n",
            "src/demo/__init__.py": "",
            "src/demo/api.py": "def supported(): pass\n",
            "tests/test_demo.py": "from demo.api import supported\n",
            "scripts/read.rb": "EXAMPLE = <<~RUBY\n  def ghost; end\nRUBY\nclass Demo\nend\n",
        }
        index = index_at(self.tempdir(), "languages", files)
        pairs = {(edge.source, edge.target) for edge in index.edges() if edge.resolved}
        self.assertTrue(
            {
                ("src/lib.rs", "src/tool.rs"),
                ("src/lib.rs", "Cargo.toml"),
                ("native/engine.cpp", "native/engine.hpp"),
                ("native/engine.cpp", "native/CMakeLists.txt"),
                ("ui/view.ts", "ui/logic.ts"),
                ("ui/view.ts", "ui/tsconfig.json"),
                ("tests/test_demo.py", "src/demo/api.py"),
                ("public/view.html", "ui/base.css"),
                ("ui/base.css", "ui/tokens.css"),
            }
            <= pairs
        )
        self.assertNotIn(("src/lib.rs", "src/absent.rs"), pairs)
        found = {(symbol.path, symbol.name) for symbol in index.symbols()}
        self.assertIn(("scripts/read.rb", "Demo"), found)
        self.assertNotIn(("scripts/read.rb", "ghost"), found)
        self.assertIn(("ui/view.ts", "render"), found)

    def test_ripper_projection_uses_declaration_nodes_and_exact_lines(self) -> None:
        # A made-up Ripper transcript with its standard positional fields.
        name = ["@const", "Model", [1, 7]]
        method = [
            "defs",
            ["var_ref", ["@kw", "self", [3, 5]]],
            ["@period", ".", [3, 9]],
            ["@ident", "plan", [3, 10]],
            None,
            None,
        ]
        tree = [
            "program",
            [["class", ["const_ref", name], None, ["bodystmt", [method], None, None, None]]],
        ]
        result = tuple(recorded_symbols("a.rb", tree))
        self.assertEqual(
            [(item.kind, item.name, item.line) for item in result],
            [("class", "Model", 1), ("def", "self.plan", 3)],
        )
        source = b"class Model\n  # invented Ruby source\n  def self.plan; end\nend\n"
        with patch("oc.engineering.ruby_ast.subprocess.run") as runner:
            runner.return_value = subprocess.CompletedProcess(
                [], 0, stdout=json.dumps(tree).encode()
            )
            self.assertEqual(parse_symbols("a.rb", source), result)
            self.assertEqual(runner.call_args.kwargs["input"], source)
            self.assertNotIn("RUBYOPT", runner.call_args.kwargs["env"])


class Compatibility(Case):
    def test_api_schema_and_dependency_findings(self) -> None:
        old = {
            "api.py": "def public(limit=4): pass\ndef removed(): pass\ndef _helper(): pass\n",
            "data.schema.json": '{"properties":{"quality":{"enum":["new","old"]}}}',
        }
        schema = {"required": ["quality"], "properties": {"quality": {"enum": ["new"]}}}
        workflow = (
            "on: push\njobs:\n  rebuild:\n    runs-on: x\n    steps:\n"
            f"      - uses: invented/pinned@{'a' * 40}\n      - uses: invented/mutable@v1\n"
        )
        new = {
            "api.py": "def public(*, limit): pass\ndef _different(): pass\n",
            "data.schema.json": json.dumps(schema),
            ".github/workflows/build.yml": workflow,
            "tests/test_api.py": "from api import public\n",
        }
        base, head = (
            index_at(self.tempdir(), name, files) for name, files in (("old", old), ("new", new))
        )
        selected = ["api.py", "data.schema.json", ".github/workflows/build.yml"]
        result = assess_changes(base, head, selected)
        self.assertEqual(result, assess_changes(base, head, selected[::-1]))
        self.assertEqual(result["verdict"], "REVIEW_REQUIRED")
        self.assertEqual(
            {(item["code"], item["subject"]) for item in result["findings"]},
            {
                ("ENGINEERING_API_SIGNATURE_CHANGED", "public"),
                ("ENGINEERING_API_REMOVED", "removed"),
                ("ENGINEERING_SCHEMA_NARROWED", "#/properties/quality"),
                ("ENGINEERING_SCHEMA_REQUIRED_ADDED", "#/properties/quality"),
                ("ENGINEERING_MUTABLE_DEPENDENCY", ""),
            },
        )
        observed = next(item for item in result["maintenance"] if item["path"] == "api.py")
        self.assertEqual(observed["tests"], ["tests/test_api.py"])
        self.assertEqual(observed["dependents"], 1)

    def test_schema_widening_and_malformed_schema(self) -> None:
        old = index_at(self.tempdir(), "initial", {"x.schema.json": '{"type": "integer"}'})
        wide = index_at(self.tempdir(), "widened", {"x.schema.json": '{"type": "number"}'})
        bad = index_at(self.tempdir(), "malformed", {"x.schema.json": "["})
        self.assertEqual(
            assess_changes(old, wide, ["x.schema.json"])["verdict"], "NO_STATIC_FINDINGS"
        )
        found = assess_changes(old, bad, ["x.schema.json"])
        self.assertEqual(found["findings"][0]["code"], "ENGINEERING_COMPATIBILITY_UNKNOWN")

    def test_scientific_impact_uses_declared_input_links(self) -> None:
        path = "methodology/invented/study.py"
        result = "methodology/invented/result.json"
        documents = {
            path: "SAMPLE_SIZE = 8\n",
            result: json.dumps({"inputs": {"study.py": "a" * 64}}),
            "README.md": f"The synthetic result is recorded in {result}.\n",
            "methodology/evidence/held/result.json": json.dumps(
                {"inputs": {"../invented/study.py": "a" * 64}}
            ),
        }
        index = index_at(self.tempdir(), "scientific-inputs", documents)
        impact = analyze(index, [path])
        self.assertIn(
            result, {item["path"] for item in impact["affected"] if item["certainty"] == "certain"}
        )
        self.assertFalse(
            any(edge.source.startswith("methodology/evidence/") for edge in index.edges())
        )

    def test_cli_and_site_index_share_the_pinned_repository_protocol(self) -> None:
        root = self.tempdir()
        write_tree(
            root,
            {
                "_includes/widget.html": b"<p>Invented</p>",
                "index.html": b"---\n---\n{% include widget.html %}\n",
                "api.py": b"def x(): pass\n",
            },
        )

        def git(*args: str) -> str:
            cmd = ["git", "-c", "user.name=Synthetic", "-c", "user.email=test@example.test", *args]
            return subprocess.check_output(cmd, cwd=root, text=True, timeout=10).strip()

        git("init", "-q")
        git("add", ".")
        git("commit", "-qm", "Initial fixture")
        base = git("rev-parse", "HEAD")
        (root / "api.py").write_text("def x(value): pass\n", encoding="utf-8")
        git("add", "api.py")
        git("commit", "-qm", "Fixture change")
        head = git("rev-parse", "HEAD")
        result = analyze(SiteIndex.at(root, head), ["_includes/widget.html"])
        self.assertIn("index.html", {item["path"] for item in result["affected"]})
        command = ("compatibility", str(root), "--base", base, "--revision", head, "api.py")
        first, second = run_cli(*command), run_cli(*command)
        self.assertEqual(first, second)
        self.assertEqual(
            (first[0], first[1]["findings"][0]["code"]), (4, "ENGINEERING_API_SIGNATURE_CHANGED")
        )
