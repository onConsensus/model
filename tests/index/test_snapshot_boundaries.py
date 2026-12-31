import json

from index.repository import SITE, Repository
from oc.index.changes import changes
from oc.index.facts import MAX_TEXT, read_facts
from oc.index.trace import trace_page, trace_source
from oc_testing import Case, run_cli


class Publication(Case):
    def test_publication_boolean_spellings_and_defaults(self) -> None:
        files = {
            f"{name}.md": f"---\npublished: {value}\n---\nSynthetic prose.\n"
            for name, value in {
                "plain": "False",
                "legacy": "no",
                "switch": "OFF",
                "quoted": '"false"',
                "unknown": "[true]",
                "visible": "TRUE",
            }.items()
        }
        files["_config.yml"] = (
            SITE["_config.yml"] + "  - scope:\n      path: default.md\n"
            "    values:\n      published: no\n      permalink: /held-by-config/\n"
        )
        files["default.md"] = "---\n---\nSynthetic prose.\n"
        index = Repository(self, SITE | files).index()
        as_of = "2026-03-01T00:00:00Z"
        for path in files.keys() - {"visible.md", "_config.yml"}:
            with self.subTest(path=path):
                page = index.pages[path]
                self.assertFalse(page.visible(as_of))
                self.assertReason("INDEX_PAGE_UNKNOWN", index.page_at, page.url)
        self.assertTrue(index.pages["visible.md"].visible(as_of))
        self.assertFalse(index.pages["visible.md"].visible("bad timestamp"))
        self.assertEqual(index.pages["default.md"].url, "/held-by-config/")
        self.assertEqual(index.pages["default.md"].basis, "config_default")
        self.assertIn(("INDEX_PUBLICATION_UNRESOLVED", "unknown.md"), index.unknowns)

    def test_unparseable_front_matter_does_not_become_a_bare_page(self) -> None:
        files = {
            "invalid.md": "---\n- published\n---\nSynthetic prose.\n",
            "truncated.md": "---\npublished: false\nSynthetic prose.\n",
        }
        index = Repository(self, SITE | files).index()
        for path in files:
            self.assertNotIn(path, index.pages)
            self.assertIn(("INDEX_NOT_PARSED", path), index.unknowns)

    def test_conflicting_addresses_and_dynamic_overrides_stay_unresolved(self) -> None:
        files = {
            "a.md": "---\npermalink: /duplicate/\n---\n",
            "b.md": "---\npermalink: /duplicate/index.html\n---\n",
            "dynamic.md": '---\npermalink: "/{{ page.slug }}/"\n---\n',
            "mapped.md": '---\nredirect_from: "/{{ page.slug }}/"\n---\n',
        }
        index = Repository(self, SITE | files).index()
        self.assertReason("INDEX_PAGE_UNKNOWN", index.page_at, "/duplicate/")
        self.assertEqual(index.page_at("a.md").path, "a.md")
        self.assertIsNone(index.pages["dynamic.md"].url)
        self.assertEqual(index.pages["mapped.md"].aliases, ())
        self.assertLessEqual(
            {
                ("INDEX_URL_CONFLICT", "a.md"),
                ("INDEX_URL_CONFLICT", "b.md"),
                ("INDEX_URL_UNRESOLVED", "dynamic.md"),
                ("INDEX_URL_UNRESOLVED", "mapped.md"),
            },
            index.unknowns,
        )

    def test_liquid_link_and_post_url_are_traced_without_evaluation(self) -> None:
        files = {
            "links.md": (
                "---\npermalink: /fixture-links/\n---\n"
                "{% link _papers/tern-original.md %}\n"
                "{% post_url 2026-01-01-tern-ballots %}\n"
                "{% link {{ page.path }} %}\n"
            ),
        }
        index = Repository(self, SITE | files).index()
        related = trace_page(index, "/fixture-links/")["related"]
        self.assertEqual(
            [(r["target"], r["line"], r["resolved"]) for r in related],
            [
                ("_papers/tern-original.md", 4, True),
                ("_posts/2026-01-01-tern-ballots.md", 5, True),
                ("./", 6, False),
            ],
        )


class PinnedGraph(Case):
    def test_local_alias_is_traced_and_nested_escape_is_refused(self) -> None:
        repository = Repository(self)
        repository.commit(
            {
                "fixture.md": "---\npermalink: /fixture/\n---\n{% include alias.html %}\n",
                "_includes/isolated.html": "Fixture markup",
            },
            links={
                "_includes/alias.html": "isolated.html",
                "deep": "_includes",
                "indirect": "deep/isolated.html",
                "outward": "../elsewhere",
                "nested-escape": "outward/../about.md",
            },
        )
        index = repository.index()
        self.assertEqual(index.tree.entries["indirect"].target, "_includes/isolated.html")
        self.assertIn(("INDEX_LINK_ESCAPE", "nested-escape"), index.unknowns)
        sources = {source["path"]: source for source in trace_page(index, "/fixture/")["sources"]}
        self.assertEqual(sources["_includes/alias.html"]["kind"], "link")
        self.assertEqual(sources["_includes/isolated.html"]["via"][-1]["relation"], "symlink")
        reverse = trace_source(index, "_includes/isolated.html")
        self.assertIn("fixture.md", {page["path"] for page in reverse["pages"]})

    def test_self_and_alias_template_cycles_are_refused(self) -> None:
        direct = Repository(self, SITE | {"_includes/head.html": "{% include head.html %}"})
        self.assertReason("INDEX_CYCLE", direct.index)
        linked = Repository(self, SITE | {"_includes/head.html": "{% include alias.html %}"})
        linked.commit({}, links={"_includes/alias.html": "head.html"})
        self.assertReason("INDEX_CYCLE", linked.index)

    def test_json_duplicate_keys_and_exact_top_level_spans(self) -> None:
        text = b'{\n"a": {\n  "b": "nested"\n},\n"b": true\n}\n'
        facts = read_facts("json", text)
        self.assertEqual(facts.keys, (("a", 2, 4), ("b", 5, 5)))
        self.assertEqual(read_facts("json", b'{"a": 1, "a": 2}').problem, "INDEX_NOT_PARSED")
        self.assertEqual(read_facts("json", b'{"a": NaN}').problem, "INDEX_NOT_PARSED")

    def test_missing_and_large_blobs_are_coverage_gaps_and_replay_stays_equal(self) -> None:
        repository = Repository(self, SITE | {"oversized.md": "x" * (MAX_TEXT + 1)})
        original = repository.index()
        self.assertEqual(original.skipped["oversized.md"], "INDEX_SKIPPED_SIZE")
        blob = original.tree.files["about.md"].removeprefix("git:")
        (repository.root / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
        rebuilt = repository.index()
        updated = original.updated(repository.root, repository.head)
        self.assertEqual(rebuilt.skipped["about.md"], "INDEX_BLOB_UNAVAILABLE")
        self.assertEqual(rebuilt.to_dict(), updated.to_dict())

    def test_inventory_exposes_modes_and_locations_and_rebuilds_byte_identically(self) -> None:
        repository = Repository(self)
        base = repository.head
        repository.commit(
            {"about.md": "---\npublished: no\n---\nUnexpected fixture prose.\n"},
            links={"about-link.md": "about.md"},
        )
        argv = ("index", str(repository.root), "--revision", repository.head, "--graph")
        code, graph = run_cli(*argv)
        self.assertEqual(code, 0)
        self.assertEqual(run_cli(*argv, "--from", base), (code, graph))
        entries = {item["path"]: item for item in graph["files"]}
        self.assertEqual(entries["about.md"]["mode"], "100644")
        self.assertEqual(entries["about-link.md"]["mode"], "120000")
        self.assertEqual(
            entries["about.md"]["front_matter"],
            [{"key": "published", "start_line": 2, "end_line": 2}],
        )
        self.assertNotIn("Unexpected fixture prose", json.dumps(graph))

    def test_ambiguous_rename_and_mode_only_change(self) -> None:
        fixture = {"left.md": "Same", "right.md": "Same", "exec.sh": "#!/bin/sh\n"}
        repository = Repository(self, fixture)
        before = repository.index()
        (repository.root / "exec.sh").chmod(0o755)
        repository.commit(
            {"left.md": None, "right.md": None, "new.md": "Same", "again.md": "Same"},
        )
        difference = changes(before, repository.index())
        self.assertEqual(difference["renamed"], [])
        self.assertEqual(difference["added"], ["again.md", "new.md"])
        self.assertEqual(difference["deleted"], ["left.md", "right.md"])
        self.assertEqual(difference["modified"], ["exec.sh"])

    def test_unknown_ref_cannot_establish_freshness(self) -> None:
        index = Repository(self).index()
        self.assertReason("INDEX_REVISION_STALE", index.tree.require_current, "refs/heads/absent")
