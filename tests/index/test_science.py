"""Synthetic publication structures, exact locators and downstream compatibility."""

import json
import os
import unittest
from time import perf_counter

from index.repository import SITE, Repository
from oc.core.canonical import digest_bytes
from oc.engineering.impact import analyze
from oc.index.changes import changes
from oc.index.science import coverage_report
from oc.index.trace import trace_page, trace_source
from oc_testing import Case, run_cli
from retrieval.libraries import REPOSITORY, Library, policy

STUDY = "_posts/2026-03-01-fixture-study.md"
ARTICLE = """\
---
title: PRIVATE-FIXTURE-TITLE
figure_data:
  chart: data/fig.csv
table_data:
  rows: data/rows.json
supporting_code: [scripts/plot.py]
glossary_terms: [quorum]
---
## 1. Methods
PRIVATE-FIXTURE-PROSE[^ref] [^missing].

[^ref]: [Citation](https://doi.org/10.5555/TERN)
    [Missing annotation](https://example.org/unknown)

## Results
![Invented figure](/chart.svg){#chart}

| Choice | Count |
| --- | ---: |
| Yes | 2 |
{: #rows}

<figure
  data-source="data/fig.csv"><img src="/chart.svg"></figure>

## Limitations
~~~text
## Fake
<figure data-source="data/fake.csv"></figure>
{% include fake.html %}
~~~
"""
FIXTURE = {
    STUDY: ARTICLE,
    "data/fig.csv": "category,number\nA,2\n",
    "data/rows.json": '{"yes":2}\n',
    "scripts/plot.py": "# Synthetic example only\n",
    "chart.svg": "<svg/>\n",
}


class ScientificIndex(Case):
    def test_scientific_sections_citations_data_and_code_have_provenance(self) -> None:
        repo = Repository(self, SITE | FIXTURE)
        index = repo.index()
        expected = coverage_report(index)
        report = next(doc for doc in expected["documents"] if doc["path"] == STUDY)
        self.assertEqual(report["blob"], index.tree.files[STUDY])
        self.assertEqual(
            [(s["kind"], s["start_line"], s["end_line"], s["declared_data"])
             for s in report["spans"]],
            [("methods", 10, 15, False), ("results", 16, 26, False),
             ("figure", 17, 17, True), ("table", 19, 21, True),
             ("figure", 24, 25, True), ("limitations", 27, 32, False)],
        )  # fmt: skip
        refs = {(r["relation"], r["target"], r["line"]) for r in report["references"]}
        self.assertEqual(refs, {
            ("figure_data", "data/fig.csv", 4), ("figure_data", "data/fig.csv", 25),
            ("table_data", "data/rows.json", 6), ("supporting_code", "scripts/plot.py", 7),
            ("term", "_data/glossary.yml", 8), ("cites", "_papers/tern-original.md", 13),
        })  # fmt: skip
        self.assertNotIn("PRIVATE-FIXTURE", json.dumps(expected))
        self.assertNotIn("fake.html", {r.target for r in index.uses(STUDY)})
        self.assertNotIn("https://example.org/unknown", json.dumps(expected))
        self.assertIn(("INDEX_CITATION_UNRESOLVED", f"{STUDY}:11"), index.unknowns)
        self.assertIn(("INDEX_CITATION_UNRESOLVED", f"{STUDY}:14"), index.unknowns)
        traced = trace_page(index, STUDY)
        self.assertIn("data/rows.json", {item["path"] for item in traced["sources"]})
        reverse = trace_source(index, "data/rows.json")
        self.assertIn(STUDY, {page["path"] for page in reverse["pages"]})
        diagnosis = analyze(index, ["data/rows.json"])
        self.assertIn(STUDY, {item["path"] for item in diagnosis["affected"]})
        self.assertEqual(
            run_cli("index", str(repo.root), "--revision", repo.head, "--science"), (0, expected)
        )

    def test_incomplete_ambiguous_and_unsafe_declarations_are_never_resolved(self) -> None:
        path = "_posts/2026-03-01-fixture-study.md"
        repo = Repository(self, SITE | {
            path: """\
---
figure_data:
  duplicate: data/fig.csv
  conflicting: data/fig.csv
  no-such: data/fig.csv
supporting_code: [../escape.py, scripts/missing.py]
---
<figure id="duplicate"></figure>
<figure id="duplicate"></figure>
<figure id="conflicting" data-source="data/rows.json"></figure>
<figure data-source="data/absent.csv"></figure>
<figure data-source="data/alias.csv"></figure>
<pre><figure data-source="data/not-a-figure.csv"></figure></pre>
[^a]: [ambiguous](https://doi.org/10.5555/tern)
""",
            "data/fig.csv": "field\n",
            "data/rows.json": "{}",
            "data/copy.csv": "field-two\n",
            "_papers/another.md": "---\ndoi: 10.5555/tern\n---\n",
        })  # fmt: skip
        repo.commit({}, links={"data/alias.csv": "../external/missing.csv"})
        before = repo.index()
        blob = before.tree.files["data/rows.json"].removeprefix("git:")
        (repo.root / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
        after = before.updated(repo.root, repo.head)
        self.assertEqual(coverage_report(after), coverage_report(repo.index()))
        science = next(doc for doc in coverage_report(after)["documents"] if doc["path"] == path)
        self.assertEqual(len([s for s in science["spans"] if s["kind"] == "figure"]), 5)
        self.assertTrue(science["references"])
        self.assertFalse(any(r["resolved"] for r in science["references"]))
        self.assertTrue(
            {
                "INDEX_REFERENCE_AMBIGUOUS",
                "INDEX_REFERENCE_MISSING",
                "INDEX_SCIENCE_DECLARATION_UNRESOLVED",
            }
            <= {u[0] for u in after.unknowns}
        )
        repo.commit({path: "---\n---\n<figure data-source='data/copy.csv'></figure>\n"})
        ready = repo.index()
        self.assertTrue(any(r.resolved and r.relation == "figure_data" for r in ready.uses(path)))
        removed = ready.tree.files["data/copy.csv"].removeprefix("git:")
        (repo.root / ".git" / "objects" / removed[:2] / removed[2:]).unlink()
        degraded = ready.updated(repo.root, repo.head)
        self.assertIn(("INDEX_BLOB_UNAVAILABLE", f"{path}:3"), degraded.unknowns)
        self.assertEqual(coverage_report(degraded), coverage_report(repo.index()))

    def test_incomplete_markup_and_missing_terms_report_exact_locations(self) -> None:
        repo = Repository(
            self,
            SITE
            | {
                STUDY: (
                    "---\nglossary_terms: [missing-term]\n---\n"
                    "<figure data-source='data/without-a-close.csv'>\n"
                ),
                "_drafts/unpublished.md": "---\n---\n## Secret methods\n",
            },
        )
        index = repo.index()
        self.assertIn(("INDEX_SCIENCE_DECLARATION_UNRESOLVED", f"{STUDY}:4"), index.unknowns)
        report = coverage_report(index)
        self.assertFalse(any(doc["path"].startswith("_drafts/") for doc in report["documents"]))
        study = next(doc for doc in report["documents"] if doc["path"] == STUDY)
        self.assertEqual(study["spans"], [])
        self.assertEqual(
            [(edge["relation"], edge["resolved"]) for edge in study["references"]],
            [("term", False)],
        )
        self.assertReason("LOCATOR_INVALID", trace_source, index, STUDY, 500)
        tree = repo._git("rev-parse", f"{repo.head}^{{tree}}")
        (repo.root / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
        self.assertReason("ENGINEERING_REPOSITORY_UNAVAILABLE", repo.index)

    def test_revision_and_original_bytes_are_verified_by_retrieval(self) -> None:
        path = "_posts/2026-03-01-café.md"
        text = "\ufeff---\r\n---\r\n## Ｍｅｔｈｏｄｓ\r\nSynthetic e\u0301.\r\n"
        repo = Repository(self, SITE | {path: text, "binary.md": "\0\0"})
        index = repo.index()
        self.assertEqual(index.skipped["binary.md"], "INDEX_SKIPPED_BINARY")
        self.assertEqual(index.read(path), text.encode())
        self.assertEqual(
            index.locate(path, 3, 4).span_digest,
            digest_bytes("## Ｍｅｔｈｏｄｓ\r\nSynthetic e\u0301.\r".encode()),
        )
        self.assertReason("LOCATOR_INVALID", index.locate, path, 4, 5)
        document = policy()
        document["scopes"][0]["revisions"] = [index.revision]
        document["scopes"][0]["rules"][0]["paths"].append("_posts/**")
        holdings = Library(document=document)
        self.assertEqual(
            holdings.add("synthetic-study", text.encode(), path=path, revision=index.revision), ()
        )
        task = holdings.task()
        good = holdings.retriever(indexes={REPOSITORY: index}).find(task, path, 1)
        self.assertEqual([hit.source.path for hit in good.result.hits], [path])
        repo.commit({path: text.replace("Synthetic", "Changed")})
        other = repo.index()
        stale = holdings.retriever(indexes={REPOSITORY: other}).find(task, path, 1)
        self.assertEqual(stale.result.hits, ())
        self.assertEqual(index.read(path), text.encode())
        self.assertReason("INDEX_REVISION_STALE", index.tree.require_current, "refs/heads/main")

    def test_static_ambiguity_and_reverse_impact_through_uncertain_edges(self) -> None:
        repo = Repository(self, SITE | {
            "_layouts/post.md": "{{ site.data.seals }}\n",
            "_data/seals.json": "{}",
            "one.md": "---\npermalink: /old/\n---\n",
            "two.md": "---\npermalink: /other/\n---\n",
            "link.md": "---\n---\n[one](/old/)\n",
            "_includes/literal.html": "{{ site.data['seals'] }}\n",
        })  # fmt: skip
        base = repo.index()
        post = "_posts/2026-01-01-tern-ballots.md"
        self.assertEqual(
            {r.target for r in base.uses(post) if r.relation == "layout" and not r.resolved},
            {"_layouts/post.html", "_layouts/post.md"},
        )
        self.assertEqual(
            {r.target for r in base.uses("_includes/literal.html") if not r.resolved},
            {"_data/seals.yml", "_data/seals.json"},
        )
        result = {page["path"]: page for page in trace_source(base, "_data/seals.json")["pages"]}
        self.assertEqual(result[post]["certainty"], "possible")
        repo.commit(
            {
                "one.md": "---\npermalink: /other/\n---\n",
                "two.md": "---\npermalink: /old/\n---\n",
            }
        )
        updated = base.updated(repo.root, repo.head)
        self.assertEqual(updated.digest, repo.index().digest)
        self.assertEqual(
            changes(base, updated)["addresses_reassigned"],
            [{"url": "/old", "from": "one.md", "to": "two.md"},
             {"url": "/other", "from": "two.md", "to": "one.md"}],
        )  # fmt: skip
        repo.commit({"one.md": "---\npermalink: /old/\n---\n"})
        conflict = repo.index()
        self.assertEqual(
            {r.target for r in conflict.uses("link.md") if not r.resolved}, {"one.md", "two.md"}
        )
        self.assertReason("INDEX_PAGE_UNKNOWN", conflict.page_at, "/old/")

    @unittest.skipUnless(os.environ.get("OC_INDEX_LARGE"), "opt-in synthetic Git benchmark")
    def test_large_incremental_snapshot_matches_clean_rebuild(self) -> None:
        fixtures = {
            f"_posts/2026-01-01-fixture-{n}.md": (
                f"---\nslug: fixture-{n}\n---\n## Methods\nSynthetic trial {n}.\n"
            )
            for n in range(8000)
        }
        repo = Repository(self, SITE | fixtures)
        base = repo.index()
        sources = list(fixtures)[:3]
        repo.commit(
            {
                sources[0]: None,
                "notes/moved.md": fixtures[sources[0]],
                sources[1]: fixtures[sources[1]].replace("Methods", "Results"),
                sources[2]: None,
            }
        )
        start = perf_counter()
        updated = base.updated(repo.root, repo.head)
        update_seconds = perf_counter() - start
        start = perf_counter()
        clean = repo.index()
        clean_seconds = perf_counter() - start
        self.assertEqual(updated.digest, clean.digest)
        self.assertEqual(coverage_report(updated), coverage_report(clean))
        self.assertEqual(updated.read_count, 1)
        self.assertGreaterEqual(updated.reused, 7998)
        print(
            f"index benchmark entries={len(clean.tree.entries)} clean={clean_seconds:.3f}s "
            f"incremental={update_seconds:.3f}s parsed={updated.read_count}/{clean.read_count} "
            f"reused={updated.reused} digest={clean.digest}"
        )
