import json
import os
import unittest
from pathlib import Path

from index.repository import FIRST, SITE, Repository
from oc.core.interfaces import RepositoryIndex
from oc.engineering.impact import analyze
from oc.index.changes import changes
from oc.index.site import SiteIndex
from oc.index.trace import trace_page, trace_source
from oc_testing import Case, run_cli

TERN = "_posts/2026-01-01-tern-ballots.md"
KELP = "_posts/2026-02-01-kelp-reads.md"


class Build(Case):
    def test_fixture_is_the_one_the_documentation_names(self) -> None:
        self.assertEqual(Repository(self).head, FIRST)

    def test_articles_and_proofs_are_distinct(self) -> None:
        index = Repository(self).index()
        self.assertIsInstance(index, RepositoryIndex)
        articles = [p.path for p in index.collection("posts") if not p.path.startswith("_drafts/")]
        self.assertEqual(articles, [TERN, KELP])
        proofs = {r.source: r.target for r in index.references if r.relation == "proves"}
        self.assertEqual(
            proofs,
            {TERN + ".ots": TERN, KELP + ".ots": KELP, "timestamps/tern-ballots.ots": TERN},
        )

    def test_addresses_and_where_they_come_from(self) -> None:
        index = Repository(self).index()
        for path, url, basis, line in (
            (TERN, "/notes/tern-ballots", "collection", 5),
            ("_papers/tern-original.md", "/papers/tern-original/", "collection", 8),
            ("glossary/quorum/index.html", "/glossary/quorum/", "front_matter", 5),
            ("glossary/lease/index.html", "/glossary/lease/", "default", 1),
            ("about.md", "/about", "plugin", 1),
            ("study/README.md", "/study/", "plugin", 1),
            ("assets/css/main.scss", "/assets/css/main.css", "default", 1),
            ("index.html", "/", "front_matter", 2),
        ):
            with self.subTest(path):
                page = index.pages[path]
                self.assertEqual((page.url, page.basis, page.basis_line), (url, basis, line))
        self.assertNotIn("README.md", index.pages)
        self.assertNotIn("methodology/evidence/run/_posts/2026-01-01-copy.md", index.pages)
        self.assertEqual(index.page_at("https://onconsensus.com/old/kelp/").path, KELP)
        self.assertReason("INDEX_PAGE_UNKNOWN", index.page_at, "/notes/later")

    def test_a_paper_is_found_by_the_work_it_annotates(self) -> None:
        page = trace_page(Repository(self).index(), "https://example.org/tern.pdf")["page"]
        self.assertEqual(page["url"], "/papers/tern-original/")
        self.assertEqual(page["annotates"]["paper_url"], "https://example.org/tern.pdf")

    def test_no_prose_or_title_is_stored(self) -> None:
        self.assertNotIn("SECRET", json.dumps(Repository(self).index().to_dict()))

    def test_references(self) -> None:
        found = {
            (r.source, r.relation, r.target, r.line, r.resolved, r.key)
            for r in Repository(self).index().references
        }
        for expected in (
            (TERN, "layout", "_layouts/post.html", 1, True, ""),
            (TERN, "member", "_authors/ada.md", 3, True, ""),
            (TERN, "member", "_series/ballots.md", 6, True, ""),
            (TERN, "data", "_data/sections.yml", 5, True, "research"),
            (TERN, "term", "_data/glossary.yml", 7, True, "quorum"),
            (TERN, "term", "_data/glossary.yml", 13, True, "lease"),
            (TERN, "links", "_papers/tern-original.md", 12, True, ""),
            ("_layouts/post.html", "includes", "_includes/", 6, False, ""),
            ("_lists/start.md", "entry", TERN, 6, True, ""),
            ("_lists/start.md", "entry", "_posts/gone.md", 8, True, ""),
            ("_data/learning_topics.yml", "next", "_papers/kelp-original.md", 4, True,
             "tern-original"),
            ("_data/seals.yml", "written_by", "scripts/build_seals.py", 1, True, ""),
            ("glossary/lease/index.html", "written_by", "scripts/build_feeds.rb", 1, False, ""),
            ("notes/tern-ballots.bib", "written_by", "scripts/build_feeds.rb", 1, False, ""),
            (".github/workflows/check.yml", "runs", "scripts/build_feeds.rb", 7, True, ""),
            (".github/workflows/check.yml", "runs", "_config.yml", 8, True, ""),
            ("scripts/test_seals.py", "imports", "scripts/build_seals.py", 1, True, ""),
        ):  # fmt: skip
            with self.subTest(expected):
                self.assertIn(expected, found)
        targets = {target for _, _, target, *_ in found}
        self.assertNotIn("_includes/never.html", targets)

    def test_origin_and_unknowns(self) -> None:
        index = Repository(self).index()
        self.assertEqual(index.origin("_data/seals.yml"), "generated")
        self.assertEqual(index.origin("glossary/lease/index.html"), "possibly_generated")
        self.assertEqual(index.origin(TERN), "source")
        self.assertEqual(index.origin("_includes/byline.html"), "source")
        self.assertEqual(
            index.unknown_list(),
            [
                {"code": "INDEX_REFERENCE_DYNAMIC", "path": path}
                for path in (
                    "_layouts/post.html", "glossary/lease/index.html",
                    "glossary/quorum/index.html", "notes/tern-ballots.bib",
                )
            ]
            + [{"code": "INDEX_REFERENCE_MISSING", "path": "_lists/start.md"}],
        )  # fmt: skip

    def test_coverage_counts_what_was_not_read(self) -> None:
        rows = {row["type"]: row for row in Repository(self).index().coverage()}
        self.assertEqual(rows[".ots"]["skipped"], {"INDEX_SKIPPED_BINARY": 3})
        self.assertEqual(rows[".png"]["read"], 0)
        self.assertEqual(rows[".md"]["skipped"], {"INDEX_SKIPPED_ARCHIVE": 1})
        self.assertEqual(sum(row["files"] for row in rows.values()), len(SITE))

    def test_broken_input_is_reported(self) -> None:
        bad = {
            "_data/glossary.yml": "a: &anchor 1\n",
            "bad.html": b"\xff\xfe".decode("latin-1"),
            "same.html": "---\npermalink: /about\n---\n",
            "odd.html": "---\npermalink: /:unheard/x\n---\n",
        }
        index = Repository(self, SITE | bad).index()
        unknown = {(u["code"], u["path"]) for u in index.unknown_list()}
        self.assertLessEqual(
            {
                ("INDEX_NOT_PARSED", "_data/glossary.yml"),
                ("INDEX_URL_CONFLICT", "same.html"),
                ("INDEX_URL_UNRESOLVED", "odd.html"),
            },
            unknown,
        )

    def test_cycles_are_refused(self) -> None:
        for loop in (
            {"_layouts/default.html": "---\nlayout: post\n---\n"},
            {"_includes/head.html": "{% include byline.html %}",
             "_includes/byline.html": "{% include head.html %}"},
        ):  # fmt: skip
            with self.subTest(sorted(loop)):
                self.assertReason("INDEX_CYCLE", Repository(self, SITE | loop).index)

    def test_links_stay_inside_the_repository(self) -> None:
        repository = Repository(self)
        repository.commit(
            {},
            links={"in.md": "about.md", "folder": "_data", "out": "../../etc/passwd",
                   "root": "/etc/passwd", "gone": "nowhere", "a": "b", "b": "a"},
        )  # fmt: skip
        index = repository.index()
        targets = {path: entry.target for path, entry in index.tree.entries.items()}
        self.assertEqual((targets["in.md"], targets["folder"]), ("about.md", "_data/"))
        self.assertEqual(
            {path: code.value for path, code in index.tree.problems.items()},
            {
                "out": "INDEX_LINK_ESCAPE", "root": "INDEX_LINK_ESCAPE",
                "gone": "INDEX_LINK_BROKEN", "a": "INDEX_LINK_BROKEN", "b": "INDEX_LINK_BROKEN",
            },
        )  # fmt: skip
        self.assertNotIn("out", index.kinds)


class Trace(Case):
    def test_page_to_sources(self) -> None:
        result = trace_page(Repository(self).index(), "/notes/tern-ballots/")
        sources = {source["path"]: source for source in result["sources"]}
        self.assertEqual(
            sources["_data/seals.yml"]["entry"],
            {"key": "tern-ballots", "start_line": 2, "end_line": 3},
        )
        self.assertEqual(
            [(v["source"], v["line"]) for v in sources["_sass/_base.scss"]["via"]],
            [(TERN, 1), ("_layouts/post.html", 2), ("_layouts/default.html", 1),
             ("_includes/head.html", 1), ("assets/css/main.scss", 3)],
        )  # fmt: skip
        self.assertEqual(result["proofs"], [TERN + ".ots", "timestamps/tern-ballots.ots"])
        self.assertIn(
            {"code": "INDEX_REFERENCE_DYNAMIC", "path": "_layouts/post.html:6"}, result["unknowns"]
        )
        self.assertNotIn(KELP, sources)

    def test_source_to_pages(self) -> None:
        index = Repository(self).index()
        result = trace_source(index, "_data/glossary.yml", 5)
        self.assertEqual(result["entry"], "lease")
        exact = {page["path"] for page in result["pages"] if page["match"] == "entry"}
        self.assertEqual(exact, {"glossary/lease/index.html", TERN})
        head = trace_source(index, "_includes/head.html")
        self.assertIn(KELP, {page["path"] for page in head["pages"]})
        self.assertEqual({page["certainty"] for page in head["pages"]}, {"certain"})
        article = trace_source(index, TERN)
        shown_on = {page["path"] for page in article["pages"]}
        self.assertEqual(shown_on, {TERN, "_lists/start.md", "index.html"})
        script = trace_source(index, "scripts/build_feeds.rb")
        self.assertEqual({page["certainty"] for page in script["pages"]}, {"possible"})
        self.assertReason("INDEX_PATH_UNKNOWN", trace_source, index, "nowhere.md")

    def test_the_engineering_area_can_consume_this_index(self) -> None:
        result = analyze(Repository(self).index(), ["_includes/head.html"])
        reached = {item["path"] for item in result["affected"]}
        self.assertLessEqual({TERN, "index.html", "about.md"}, reached)


class Incremental(Case):
    EDITS: tuple[tuple[str, dict[str, str | None]], ...] = (
        ("data edit", {"_data/glossary.yml": "quorum:\n  display: Q\n"}),
        ("rename", {TERN: None, "_posts/2026-01-01-ballots-again.md": SITE[TERN]}),
        ("deletion", {"_includes/byline.html": None}),
        ("configuration", {"_config.yml": SITE["_config.yml"].replace("/notes/", "/n/")}),
        ("new kind of the same bytes", {"_includes/copy.html": SITE["index.html"]}),
        ("plugin removed", {"Gemfile.lock": "\n"}),
    )

    def test_equals_a_clean_rebuild(self) -> None:
        repository = Repository(self)
        index = repository.index()
        for name, edit in self.EDITS:
            with self.subTest(name):
                commit = repository.commit(edit)
                index = index.updated(repository.root, commit)
                self.assertLessEqual(index.read_count, 1)
                clean = repository.index()
                self.assertEqual(index.to_dict(), clean.to_dict())
                self.assertEqual(index.digest, clean.digest)

    def test_a_fact_is_not_reused_for_another_file_type(self) -> None:
        repository = Repository(self)
        first = repository.index()
        commit = repository.commit({"about.md": None, "about.txt": SITE["about.md"]})
        self.assertEqual(first.updated(repository.root, commit).read_count, 1)

    def test_changes(self) -> None:
        repository = Repository(self)
        old = repository.index()
        repository.commit({
            KELP: None, KELP + ".ots": None, "_posts/2026-02-01-kelp-moved.md": SITE[KELP],
            "about.md": "Edited.\n", "new.html": "---\n---\n",
        })  # fmt: skip
        result = changes(old, repository.index())
        self.assertEqual(
            result["renamed"], [{"from": KELP, "to": "_posts/2026-02-01-kelp-moved.md"}]
        )
        self.assertEqual(result["deleted"], [KELP + ".ots"])
        self.assertEqual((result["modified"], result["added"]), (["about.md"], ["new.html"]))
        self.assertEqual(
            result["addresses_lost"],
            [{"url": "/notes/kelp-reads", "path": KELP, "source_kept": False}],
        )


class Commands(Case):
    def test_replay_is_identical(self) -> None:
        repository = Repository(self)
        base, root = repository.head, str(repository.root)
        head = repository.commit({"about.md": "Edited.\n"})
        for argv in (
            ("index", root, "--revision", head, "--from", base, "--current", "refs/heads/main"),
            ("trace", "page", root, "--revision", base, "/notes/tern-ballots"),
            ("trace", "source", root, "--revision", base, "_data/glossary.yml:2"),
        ):
            with self.subTest(argv[0]):
                first = run_cli(*argv)
                self.assertEqual(first[0], 0)
                self.assertEqual(first, run_cli(*argv))

    def test_a_stale_revision_is_refused(self) -> None:
        repository = Repository(self)
        old, root = repository.head, str(repository.root)
        head = repository.commit({"about.md": "Edited.\n"})
        stale = ("trace", "page", root, "--revision", old, "--current", "refs/heads/main", "/")
        code, output = run_cli(*stale)
        self.assertEqual((code, output["error"]["code"]), (3, "INDEX_REVISION_STALE"))
        index = repository.index(old)
        self.assertReason("INDEX_REVISION_STALE", index.require, "git:" + head)
        for moving in ("main", "HEAD"):
            code, output = run_cli("index", root, "--revision", moving)
            self.assertEqual((code, output["error"]["code"]), (3, "ENGINEERING_REVISION_INVALID"))


@unittest.skipUnless(os.environ.get("OC_WEBSITE"), "set OC_WEBSITE to a local clone")
class Baseline(Case):
    """Facts of the real publication at the pinned commit. Needs a clone, so CI skips it."""

    COMMIT = "407419843836b239379ecd340e358ed49fcc5aee"

    def test_baseline(self) -> None:
        index = SiteIndex.at(Path(os.environ["OC_WEBSITE"]), self.COMMIT)
        posts = [p for p in index.collection("posts") if p.path.startswith("_posts/")]
        proofs = [p for p in index.kinds if p.startswith("_posts/") and p.endswith(".ots")]
        self.assertEqual((len(posts), len(proofs)), (13, 13))
        page = trace_page(index, "https://bitcoin.org/bitcoin.pdf")["page"]
        self.assertEqual(page["url"], "/papers/bitcoin-a-peer-to-peer-electronic-cash-system/")
        result = trace_page(index, posts[0].url or "")
        paths = {source["path"] for source in result["sources"]}
        self.assertLessEqual({"_layouts/post.html", "_data/sections.yml", "_config.yml"}, paths)
