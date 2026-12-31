import json
import os
import subprocess
import unittest
from pathlib import Path
from typing import Any

from engineering.sites import SITE, index_of
from oc.core.contracts import Receipt
from oc.core.interfaces import RepositoryIndex
from oc.engineering.impact import analyze, explain_lines
from oc.engineering.scan import StaticIndex
from oc.engineering.sources import DirectorySource, GitSource
from oc.engineering.workflows import parse_workflow, path_filter
from oc_testing import FIXTURES, Case, run_cli, write_tree


def affected(result: dict[str, Any], certainty: str = "certain") -> set[str]:
    return {a["path"] for a in result["affected"] if a["certainty"] == certainty}


def unknown(result: dict[str, Any], code: str) -> set[str]:
    return {u["path"] for u in result["unknowns"] if u["code"] == code}


class Scan(Case):
    def edges(self, source: str) -> set[tuple[str, str, int, bool]]:
        return {
            (e.relation, e.target, e.line, e.resolved)
            for e in index_of(self).edges()
            if e.source == source
        }

    def test_edges(self) -> None:
        self.assertIsInstance(index_of(self), RepositoryIndex)
        for source, expected in (
            ("_layouts/post.html", {
                ("layout", "_layouts/default.html", 2, True),
                ("includes", "_includes/byline.html", 4, True),
                ("includes", "_includes/", 5, False),
            }),
            ("_includes/head.html", {("asset", "assets/css/main.scss", 1, True)}),
            ("_includes/byline.html", {("data", "_data/people.yml", 1, True)}),
            ("_posts/2026-01-01-demo.md", {
                ("config", "_config.yml", 1, True),
                ("layout", "_layouts/post.html", 1, True),
                ("member", "_authors/ada.md", 3, True),
            }),
            ("assets/css/main.scss", {("imports", "_sass/_base.scss", 4, True)}),
            ("scripts/build_stats.py", {
                ("imports", "scripts/helper.py", 3, True),
                ("mentions", "_data/stats.json", 8, True),
            }),
            ("_data/stats.json", {("written_by", "scripts/build_stats.py", 1, False)}),
            ("scripts/check.rb", {
                ("imports", "scripts/lib/rules.rb", 1, True),
                ("mentions", "_data/people.yml", 4, True),
            }),
            ("scripts/shot.js", {("imports", "scripts/page.js", 1, True)}),
            ("tools/main.go", {("imports", "tools/lib/", 3, True), ("config", "go.mod", 1, True)}),
            ("README.md", {("documents", "scripts/check.rb", 1, True)}),
            (".github/workflows/check.yml", {
                ("runs", "scripts/check.rb", 17, True),
                ("runs", "scripts/test_helper.py", 25, True),
                ("runs", "scripts/shot.js", 26, True),
            }),
            ("methodology/evidence/old/scripts/helper.py", set()),
        ):  # fmt: skip
            with self.subTest(source=source):
                self.assertEqual(self.edges(source), expected)

    def test_kinds(self) -> None:
        kinds = {f.path: f.kind for f in index_of(self).files()}
        for path, kind in (
            ("index.html", "page"), ("_posts/2026-01-01-demo.md", "page"),
            ("_drafts/later.md", "draft"), ("README.md", "document"),
            ("methodology/demo/study.py", "experiment"), ("scripts/test_helper.py", "test"),
            ("methodology/evidence/old/scripts/helper.py", "evidence"),
            ("assets/css/main.scss", "style"), ("_includes/head.html", "template"),
        ):  # fmt: skip
            self.assertEqual(kinds[path], kind, path)

    def test_symbols(self) -> None:
        found = {(s.path, s.name, s.kind, s.line, s.end_line) for s in index_of(self).symbols()}
        for symbol in (
            ("scripts/build_stats.py", "main", "function", 7, 8),
            ("scripts/check.rb", "Check", "class", 2, None),
            ("scripts/check.rb", "run", "def", 3, None),
            ("scripts/shot.js", "shoot", "function", 3, None),
            ("tools/main.go", "main", "func", 5, None),
        ):
            self.assertIn(symbol, found)

    def test_unreadable_files_are_reported(self) -> None:
        index = index_of(self, {"scripts/bad.py": "def (:\n", "broken.md": "---\na: &x 1\n---\n"})
        self.assertEqual(
            index.unscanned,
            {
                "scripts/bad.py": "ENGINEERING_NOT_SCANNED",
                "broken.md": "ENGINEERING_YAML_UNSUPPORTED",
            },
        )
        self.assertIn("broken.md", unknown(analyze(index, ["index.html"]),
                                           "ENGINEERING_YAML_UNSUPPORTED"))  # fmt: skip


class Impact(Case):
    def analyze(self, *changed: str, **changes: str | None) -> dict[str, Any]:
        return analyze(index_of(self, changes), list(changed))

    def jobs(self, result: dict[str, Any]) -> dict[str, str]:
        return {j["job"]: j["uses_affected"] for w in result["workflows"] for j in w["jobs"]}

    def test_include(self) -> None:
        result = self.analyze("_includes/byline.html")
        self.assertEqual(
            affected(result), {"_layouts/post.html", "_posts/2026-01-01-demo.md"}
        )  # the home page lists posts, but their source did not change
        self.assertEqual(affected(result, "possible"), set())
        self.assertEqual(self.jobs(result)["build"], "yes")
        self.assertEqual(result["evidence"]["device"], {"needed": True, "state": "NOT_RUN"})

    def test_dynamic_include_is_possible_not_absent(self) -> None:
        result = self.analyze("_includes/quiet.html")
        self.assertEqual(affected(result), set())
        self.assertEqual(
            affected(result, "possible"), {"_layouts/post.html", "_posts/2026-01-01-demo.md"}
        )
        self.assertEqual(unknown(result, "ENGINEERING_REFERENCE_DYNAMIC"), {"_layouts/post.html"})
        self.assertEqual(self.jobs(result)["build"], "yes")

    def test_post_reaches_listings(self) -> None:
        self.assertIn("index.html", affected(self.analyze("_posts/2026-01-01-demo.md")))

    def test_style_needs_visual_and_device_evidence(self) -> None:
        result = self.analyze("_sass/_base.scss")
        self.assertIn("index.html", affected(result))
        self.assertTrue(all(kind["needed"] for kind in result["evidence"].values()))
        self.assertEqual({k["state"] for k in result["evidence"].values()}, {"NOT_RUN"})
        self.assertFalse(self.analyze("_data/people.yml")["evidence"]["visual"]["needed"])

    def test_generator_may_change_a_page(self) -> None:
        result = self.analyze("scripts/helper.py")
        self.assertIn("scripts/test_helper.py", affected(result))
        self.assertLessEqual({"_data/stats.json", "stats.html"}, affected(result, "possible"))
        jobs = self.jobs(result)
        self.assertEqual((jobs["tests"], jobs["lanes"], jobs["build"]), ("yes", "no", "possibly"))

    def test_study_named_by_directory(self) -> None:
        result = self.analyze(
            "methodology/demo/study.py", **{"scripts/check.rb": "STUDIES = ['demo']\n"}
        )
        self.assertEqual(affected(result, "possible"),
                         {"scripts/check.rb", ".github/workflows/check.yml"})  # fmt: skip
        self.assertEqual(self.jobs(result)["lanes"], "possibly")

    def test_chain_is_exact(self) -> None:
        result = self.analyze("_data/people.yml")
        post = next(a for a in result["affected"] if a["path"].startswith("_posts/"))
        self.assertEqual(
            [(e["source"], e["line"]) for e in post["via"]],
            [("_includes/byline.html", 1), ("_layouts/post.html", 4), (post["path"], 1)],
        )

    def test_deleted_file_with_users(self) -> None:
        result = analyze(index_of(self, {"_includes/byline.html": None}), ["_includes/byline.html"])
        self.assertEqual(result["changed"][0]["present"], False)
        self.assertEqual(unknown(result, "ENGINEERING_REFERENCE_MISSING"), {"_layouts/post.html"})

    def test_workflow_filters_and_permissions(self) -> None:
        def state(result: dict[str, Any]) -> dict[str, str]:
            return {w["name"]: w["state"] for w in result["workflows"]}

        self.assertEqual(state(self.analyze("scripts/check.rb"))["check"], "TRIGGERED")
        self.assertEqual(state(self.analyze("scripts/shot.js"))["check"], "FILTERED_OUT")
        jobs = {j["job"]: j for w in self.analyze("scripts/helper.py")["workflows"]
                for j in w["jobs"]}  # fmt: skip
        self.assertEqual(jobs["lanes"]["permissions"], {"contents": "read"})
        self.assertEqual(jobs["tests"]["permissions"], {"contents": "none"})
        self.assertIsNone(jobs["build"]["permissions"])
        self.assertTrue(jobs["tests"]["conditional"])
        self.assertEqual(jobs["tests"]["needs"], ["lanes"])

    def test_glob_rules(self) -> None:
        self.assertIs(path_filter(["a/*"], "a/b/c"), False)
        self.assertIs(path_filter(["**/c", "!a/**"], "a/b/c"), False)
        self.assertIs(path_filter(["!a/**", "**/c"], "a/b/c"), True)
        self.assertIs(path_filter(["**.md"], "a/b.md"), True)
        self.assertIsNone(path_filter(["a/[bc]"], "a/b"))

    def test_workflow_with_unknown_need(self) -> None:
        text = "on: push\njobs:\n  a:\n    needs: gone\n    runs-on: x\n"
        self.assertReason("ENGINEERING_REFERENCE_MISSING", parse_workflow, "w.yml", text)

    def test_refused_paths(self) -> None:
        self.assertReason("PATH_ESCAPE", self.analyze, "../secret")
        self.assertReason("ENGINEERING_FILE_UNKNOWN", self.analyze)


class Explanation(Case):
    def test_lines(self) -> None:
        index = index_of(self)
        result = explain_lines(index, "scripts/helper.py", 2, 2, symbols=index.symbols())
        self.assertEqual([s["name"] for s in result["symbols"]], ["text"])
        self.assertEqual(result["tests"], ["scripts/test_helper.py"])
        self.assertEqual([j["job"] for j in result["jobs"]], ["tests"])
        self.assertEqual(result, explain_lines(index_of(self), "scripts/helper.py", 2, 2,
                                               symbols=index.symbols()))  # fmt: skip

    def test_missing_target_and_file(self) -> None:
        index = index_of(self, {"_includes/byline.html": None})
        result = explain_lines(index, "_layouts/post.html", 4, 5)
        self.assertEqual(
            unknown(result, "ENGINEERING_REFERENCE_MISSING"), {"_includes/byline.html"}
        )
        self.assertReason("ENGINEERING_FILE_UNKNOWN", explain_lines, index, "gone", 1, 1)
        self.assertReason("LOCATOR_INVALID", explain_lines, index, "index.html", 90, 91)

    def test_receipts(self) -> None:
        bundle = FIXTURES / "core" / "supported"
        code, document = run_cli("explain", str(bundle))
        self.assertEqual(code, 0)
        receipt = Receipt.from_dict(document)
        source = receipt.evidence_refs[0]
        exact = (bundle / source.path).read_text()
        for text, revision, current in (
            (exact, source.revision, True),
            (exact + "\n", source.revision, False),
            (exact, "fixture:other", False),
        ):
            index = index_of(self, {source.path: text}, revision=revision)
            result = explain_lines(index, source.path, 1, 1, receipts=[receipt])
            self.assertEqual([r["current"] for r in result["receipts"]], [current])
            stale = unknown(result, "ENGINEERING_RECEIPT_STALE")
            self.assertEqual(stale, set() if current else {source.path})


class Sources(Case):
    def test_partial_snapshot_keeps_available_blobs_and_reports_missing_ones(self) -> None:
        root = self.tempdir()
        write_tree(
            root,
            {
                "missing.py": b"print('invented missing blob')\n",
                "present.py": b"def present(): pass\n",
            },
        )

        def git(*args: str) -> str:
            cmd = ["git", "-c", "user.name=Synthetic", "-c", "user.email=test@example.test", *args]
            return subprocess.check_output(cmd, cwd=root, text=True, timeout=10).strip()

        git("init", "-q")
        git("add", ".")
        git("commit", "-qm", "Synthetic partial snapshot")
        revision = git("rev-parse", "HEAD")
        oid = git("rev-parse", "HEAD:missing.py")
        (root / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
        source = GitSource(root, revision)
        source.load(["missing.py", "present.py"])
        self.assertReason("ENGINEERING_FILE_UNAVAILABLE", source.read, "missing.py")
        self.assertEqual(source.read("present.py"), b"def present(): pass\n")
        index = StaticIndex(source)
        self.assertEqual(index.unscanned["missing.py"], "ENGINEERING_FILE_UNAVAILABLE")
        self.assertEqual([symbol.name for symbol in index.symbols()], ["present"])

    def test_directory(self) -> None:
        root = self.tempdir()
        write_tree(root, {"a.txt": b"a"})
        (root / "link").symlink_to("/etc/hostname")
        source = DirectorySource(root, "fixture:x")
        self.assertEqual((list(source.files), source.skipped), (["a.txt"], ("link",)))
        (root / "a.txt").write_bytes(b"b")
        self.assertReason("DIGEST_MISMATCH", source.read, "a.txt")
        self.assertReason("ENGINEERING_REVISION_INVALID", DirectorySource, root, "git:" + "0" * 40)

    def git(self, root: Path, *args: str) -> str:
        env = {"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull, "HOME": str(root)}
        env |= {f"GIT_{who}_{what}": "synthetic" for who in ("AUTHOR", "COMMITTER")
                for what in ("NAME", "EMAIL")}  # fmt: skip
        done = subprocess.run(["git", "-C", str(root), *args], env=env, check=True,  # noqa: S607
                              capture_output=True, text=True)  # fmt: skip
        return done.stdout.strip()

    def test_git_reads_the_commit_not_the_working_tree(self) -> None:
        root = self.tempdir()
        write_tree(root, {name: text.encode() for name, text in SITE.items()})
        (root / "link").symlink_to("README.md")
        self.git(root, "init", "-q")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "synthetic")
        commit = self.git(root, "rev-parse", "HEAD")
        args = ("impact", str(root), "--revision", commit, "_includes/byline.html")
        before = run_cli(*args)
        self.assertEqual(before[0], 0)
        self.assertEqual(before[1]["revision"], f"git:{commit}")
        expected = analyze(index_of(self), ["_includes/byline.html"])
        self.assertEqual(before[1]["affected"], expected["affected"])
        self.assertEqual(unknown(before[1], "ENGINEERING_NOT_SCANNED"), {"link"})
        (root / "_layouts/post.html").write_text("changed, not committed")
        self.assertEqual(run_cli(*args), before)

        self.assertReason("ENGINEERING_REVISION_INVALID", GitSource, root, "main")
        tree = self.git(root, "rev-parse", "HEAD^{tree}")
        self.assertReason("ENGINEERING_REVISION_INVALID", GitSource, root, tree)
        self.assertReason("ENGINEERING_REPOSITORY_UNAVAILABLE", GitSource, root, "0" * 40)

    def test_command_line(self) -> None:
        root = self.tempdir()
        write_tree(root, {name: text.encode() for name, text in SITE.items()})
        args = ("source", str(root), "--revision", "fixture:site")
        code, result = run_cli(*args, "scripts/check.rb:3-4")
        self.assertEqual((code, result["locator"]["end_line"]), (0, 4))
        self.assertEqual(json.dumps(run_cli(*args, "scripts/check.rb:3-4")[1]), json.dumps(result))
        self.assertEqual(run_cli(*args, "scripts/check.rb")[0], 3)


if __name__ == "__main__":
    unittest.main()
