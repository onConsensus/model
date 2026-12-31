import json
from fractions import Fraction
from typing import Any

from factcheck.dossier_cases import ARTICLE, FOLDER, files
from factcheck.study import AS_OF
from oc.core.canonical import digest_bytes
from oc.core.offline import DirectoryResolver, SnapshotPolicy
from oc.factcheck.dossier import dossier
from oc.factcheck.facts import Evidence, factor
from oc.factcheck.figures import labels
from oc.factcheck.plan import read_plan
from oc_testing import Case, read_tree, run_cli, write_tree


class TechnicalDossier(Case):
    def make(
        self,
        article: bytes = ARTICLE,
        *,
        allowed: bool = True,
        stale: bool = False,
        tamper: bool = False,
        denominator_column: int | None = None,
        **chart: Any,
    ) -> dict[str, Any]:
        bundle = files(article, **chart)
        folder = self.tempdir()
        write_tree(folder, bundle)
        if tamper:
            (folder / "results.json").write_text("{}", encoding="utf-8")
        policy = json.loads(bundle["policy.json"])
        if not allowed:
            policy["rules"].clear()
        rights = SnapshotPolicy(policy)
        reader = Evidence(DirectoryResolver(folder), rights, rights.revision, AS_OF)
        request = json.loads(bundle["request.json"])
        if denominator_column is not None:
            request["charts"][0]["denominator_column"] = denominator_column
        return dossier(article + b"\n" if stale else article, request, reader)

    def codes(self, report: dict[str, Any]) -> set[str]:
        return {f["code"] for f in report["findings"]}

    def test_committed_fixtures_and_clean_report(self) -> None:
        self.assertEqual(read_tree(FOLDER), files())
        report = self.make()
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["article"], digest_bytes(ARTICLE))
        self.assertEqual(report["coverage"]["with_reference"], report["coverage"]["statements"])
        self.assertGreaterEqual(report["coverage"]["statements"], 2)

    def test_abstract_mutation_and_source_locator(self) -> None:
        changed = ARTICLE.replace(b"41.25 ms", b"52.25 ms", 1)
        report = self.make(changed)
        (mismatch,) = [f for f in report["findings"] if f["code"] == "FACTCHECK_VALUE_DIFFERS"]
        self.assertEqual(mismatch["outcome"], "FAIL")
        self.assertLess(mismatch["line"], mismatch["related_line"])
        self.assertEqual(mismatch["source"]["pointer"], "/median")
        second = ARTICLE.replace(b"41.25 ms", b"41.25 s", 1)
        self.assertIn("FACTCHECK_UNIT_DIFFERS", self.codes(self.make(second)))

    def test_literal_notation_and_missing_qualifications(self) -> None:
        changed = ARTICLE.replace(
            b"the run count.",
            b"the run count.\n\n\\(n\\) denotes the fault count.\n\n$$n=2k$$",
        ).replace(b"## Limitations", b"## Extra")
        codes = self.codes(self.make(changed))
        self.assertTrue(
            {
                "FACTCHECK_SYMBOL_DEFINITION_CONFLICT",
                "FACTCHECK_SYMBOL_UNDEFINED",
                "FACTCHECK_SECTION_LIMITATIONS_MISSING",
            }
            <= codes
        )

    def test_reference_coverage_is_structural(self) -> None:
        changed = ARTICLE.replace(b"Table #medians", b"Table #missing").replace(
            b"41.25 ms.[^result]", b"41.25 ms.[^imagined]", 1
        )
        report = self.make(changed)
        self.assertTrue(
            {
                "FACTCHECK_VISUAL_REFERENCE_UNRESOLVED",
                "FACTCHECK_CITATION_TARGET_MISSING",
            }
            <= self.codes(report)
        )
        self.assertEqual(report["coverage"]["with_reference"] + 1, report["coverage"]["statements"])

    def test_claim_types_and_unclosed_fence_examples(self) -> None:
        article = (
            ARTICLE
            + b"""
## Discussion

The theorem follows by induction.[^result]

This suggests a limited interpretation.[^result]

````example
```
| Synthetic fixture | Token |
| --- | --- |
| 5 | 6 |
![example](/hidden.svg)
"""
        )
        report = self.make(article)
        self.assertEqual(
            {s["kind"] for s in report["statements"]},
            {
                "experimental",
                "theoretical",
                "interpretive",
            },
        )
        self.assertFalse(
            any(i.name == "hidden.svg" or "fixture" in i.text for i in read_plan(article))
        )

    def test_chart_scale_denominators_and_table_comparison(self) -> None:
        bad_chart = self.make(ticks=["40", "45", "50"], measure="rate", values=["41.25", "51"])
        self.assertTrue(
            {
                "FACTCHECK_CHART_BAR_BASELINE_REVIEW",
                "FACTCHECK_CHART_VALUES_OUTSIDE_AXIS",
                "FACTCHECK_CHART_DENOMINATOR_UNSTATED",
                "FACTCHECK_CHART_TABLE_VALUE_DIFFERS",
            }
            <= self.codes(bad_chart)
        )
        log = self.make(scale="log", mark="line")
        self.assertIn("FACTCHECK_CHART_NONPOSITIVE_LOG", self.codes(log))
        unequal = self.make(ticks=["0", "24", "60"])
        self.assertIn("FACTCHECK_CHART_TICKS_UNEVEN", self.codes(unequal))

    def test_rate_denominator_must_be_visible_and_agree(self) -> None:
        totals = {"measure": "rate", "denominators": [40, 50]}
        self.assertIn("FACTCHECK_CHART_TABLE_DENOMINATOR_UNSTATED",
                      self.codes(self.make(**totals)))  # fmt: skip
        reported = ARTICLE.replace(b"First | 41.25", b"First | 41.25% of 40").replace(
            b"Second | 55.5", b"Second | 55.5% of 50"
        )
        self.assertNotIn("FACTCHECK_CHART_TABLE_DENOMINATOR_UNSTATED",
                         self.codes(self.make(reported, **totals)))  # fmt: skip
        wrong = reported.replace(b"of 50", b"of 60")
        self.assertIn("FACTCHECK_CHART_TABLE_DENOMINATOR_DIFFERS",
                      self.codes(self.make(wrong, **totals)))  # fmt: skip

    def test_explicit_denominator_column_completes_the_coverage_check(self) -> None:
        article = (
            ARTICLE.replace(
                b"| Series | Median (ms) |\n| --- | --- |",
                b"| Series | Median | Trials |\n| --- | --- | --- |",
            )
            .replace(b"First | 41.25 |", b"First | 41.25 | 40 |")
            .replace(b"Second | 55.5 |", b"Second | 55.5 | 50 |")
        )
        report = self.make(article, measure="rate", denominators=[40, 50], denominator_column=3)
        self.assertEqual(report["findings"], [])

    def test_denied_modified_or_stale_evidence_stays_open(self) -> None:
        for report in (self.make(allowed=False), self.make(tamper=True)):
            self.assertIn("FACTCHECK_DOSSIER_EVIDENCE_UNAVAILABLE", self.codes(report))
            self.assertTrue(all(f["source"] is None for f in report["findings"]))
        stale = self.make(stale=True, ticks=["40", "50"])
        self.assertIn("FACTCHECK_DOSSIER_DRAFT_STALE", self.codes(stale))
        self.assertNotIn("FACTCHECK_CHART_BAR_BASELINE_REVIEW", self.codes(stale))

    def test_cli_is_replayable(self) -> None:
        command = ("factcheck", "dossier", str(FOLDER / "article.md"), str(FOLDER / "request.json"),
                   "--policy", str(FOLDER / "policy.json"), "--as-of", AS_OF)  # fmt: skip
        one, two = run_cli(*command), run_cli(*command)
        self.assertEqual(one[0], 0, one)
        self.assertEqual(one, two)

    def test_rate_conversions_preserve_dimension(self) -> None:
        self.assertEqual(factor("vote/min", "vote/s"), Fraction(1, 60))
        self.assertEqual(factor("mb/s", "kb/min"), Fraction(60000))
        self.assertIsNone(factor("vote/s", "vote/kb"))

    def test_svg_text_requires_utf8(self) -> None:
        content = "<svg><text>Label</text></svg>"
        self.assertEqual(labels(content.encode()), ("Label",))
        self.assertIsNone(labels(content.encode("utf-16")))
