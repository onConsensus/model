import json
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any

from factcheck.study import (
    ARTICLE,
    AS_OF,
    BINDINGS,
    FACTS,
    FIGURE,
    FOLDER,
    RESULT,
    SENTENCE,
    bind,
    evidence,
    fact,
    files,
    policy,
    source,
)
from index.repository import SITE, Repository
from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import SourceRef
from oc.core.offline import DirectoryResolver, SnapshotPolicy
from oc.factcheck.assessments import Assessments
from oc.factcheck.compare import compare
from oc.factcheck.coverage import coverage
from oc.factcheck.facts import Evidence, Fact, one_unit
from oc.factcheck.plan import effect, numbers, quantifier, read_plan
from oc.factcheck.review import review
from oc_testing import Case, read_tree, run_cli, write_tree


class Base(Case):
    def folder(self, **extra: bytes) -> Path:
        folder = self.tempdir()
        write_tree(folder, files() | extra)
        return folder

    def review(self, article: str = ARTICLE, document: Any = None, *, rules: Any = None,
               validator: Any = None, **extra: bytes) -> dict[str, Any]:  # fmt: skip
        rights = SnapshotPolicy(rules or policy())
        resolver = DirectoryResolver(self.folder(**extra))
        reader = Evidence(resolver, rights, rights.revision, AS_OF)
        document = document or evidence()
        return review(article.encode(), document, reader, validator)

    def found(self, result: dict[str, Any], severity: str | None = None) -> set[tuple[str, str]]:
        """Codes with the item they are about, without the unbound items."""
        return {
            (q["code"].removeprefix("FACTCHECK_"), q["observed"]["name"])
            for q in result["queue"]
            if q["code"] != "FACTCHECK_UNBOUND" and severity in (None, q["severity"])
        }


class Reading(Case):
    def test_items_and_lines(self) -> None:
        items = [(i.kind, i.name, i.start_line, i.end_line) for i in read_plan(ARTICLE.encode())]
        self.assertEqual(items[:2], [("sentence", "", 5, 5), ("sentence", "", 5, 6)])
        for expected in (
            ("table_cell", "tide:latency/head/2", 11, 11),
            ("table_cell", "tide:latency/2/3", 14, 14),
            ("figure", "images/latency.svg", 18, 18),
            ("caption", "images/latency.svg", 19, 19),
        ):
            self.assertIn(expected, items)
        self.assertEqual(sum(kind == "sentence" for kind, *_ in items), 4)

    def test_equations_and_code(self) -> None:
        text = b"All is \\(n > 3f\\) here.\n\n$$\nq = 2f + 1\n$$\n\n```\nall 9 = 9\n```\n"
        items = read_plan(text)
        found = [(i.text, i.start_line, i.end_line) for i in items if i.kind == "equation"]
        self.assertEqual(found, [("n > 3f", 1, 1), ("q = 2f + 1", 3, 5)])
        self.assertFalse([i for i in items if "9" in i.text])

    def test_numbers(self) -> None:
        for text, expected in {
            "41.50 ms": [("41.50", 2, None)],
            "1,250 of the 2,900 runs": [("1250", 0, "2900")],
            "three out of ten": [("3", 0, "10")],
            "−4 and +2": [("-4", 0, None), ("2", 0, None)],
            "version 1.2.3, RFC-791, v2, 1/3": [],
        }.items():
            with self.subTest(text):
                found = [(str(n.value), n.places, None if n.of is None else str(n.of))
                         for n in numbers(text)]  # fmt: skip
                self.assertEqual(found, expected)

    def test_strength_of_words(self) -> None:
        self.assertEqual(quantifier("It always finished"), ("all", "always"))
        self.assertEqual(quantifier("nearly all runs"), ("most", "most"))
        self.assertIsNone(quantifier("38 of all 40 runs, no more than 9"))
        self.assertEqual(effect("Locks cause delay"), ("causal", "cause"))
        self.assertIsNone(effect("more than 9 runs"))
        self.assertNotEqual(one_unit("percentage points"), one_unit("percent"))


class Mutations(Base):
    """Each change keeps every document valid."""

    def test_clean_control(self) -> None:
        result = self.review()
        self.assertEqual(self.found(result), set())
        self.assertEqual({q["severity"] for q in result["queue"]}, {"low"})
        self.assertGreater(len(result["passed"]), 20)

    def test_the_five_mutations(self) -> None:
        figure = "images/latency.svg"
        bindings = [bind("sentence", "median latency of", "tide-median"), *BINDINGS[1:]]
        for old, new, expected in (
            ("| 38 of 40 |", "| 38 of 44 |", ("DENOMINATOR_DIFFERS", "tide:latency/1/3")),
            (">Median latency on", ">Mean latency on", ("STATISTIC_DIFFERS", figure)),
            ("took 41.25", "took 14.25", ("VALUE_DIFFERS", figure)),
            ("In most runs", "In all runs", ("QUANTIFIER_STRONGER", "")),
            ("had a lower", "caused a lower", ("CAUSE_UNSUPPORTED", "")),
        ):
            with self.subTest(new):
                self.assertIn(old, ARTICLE)
                result = self.review(ARTICLE.replace(old, new), evidence(bindings=bindings))
                self.assertEqual(self.found(result), {expected})
        seconds = FIGURE.replace(b"Latency (ms)", b"Latency (s)")
        document = evidence()
        document["figures"][0]["source"] = source("latency.svg", seconds)
        result = self.review(document=document, **{"latency.svg": seconds})
        self.assertEqual(self.found(result), {("UNIT_DIFFERS", figure)})

    def test_numbers_that_are_wrong_in_other_ways(self) -> None:
        for old, new, code in (
            ("41 ms", "42 ms", "ROUNDING_DIFFERS"),
            ("41 ms", "4,125 ms", "SCALE_DIFFERS"),
            ("41 ms", "41 s", "UNIT_DIFFERS"),
            ("41 ms", "41", "UNIT_UNSTATED"),
            ("41 ms", "97 ms", "VALUE_DIFFERS"),
            ("latency of 41 ms", "latency", "VALUE_UNSTATED"),
        ):
            with self.subTest(new):
                self.assertIn(
                    code, {c for c, _ in self.found(self.review(ARTICLE.replace(old, new, 1)))}
                )

    def test_a_converted_unit_is_right(self) -> None:
        result = self.review(ARTICLE.replace("of 41 ms", "of 0.041 s"))
        self.assertEqual(self.found(result), set())

    def test_a_legend_must_match_the_table(self) -> None:
        changed = FIGURE.replace(b"Locking", b"Blocking")
        document = evidence()
        document["figures"][0]["source"] = source("latency.svg", changed)
        self.assertEqual(self.found(self.review(document=document, **{"latency.svg": changed})),
                         {("LABEL_DIFFERS", "images/latency.svg")})  # fmt: skip
        self.assertIn(
            ("LABEL_DIFFERS", "images/latency.svg"),
            self.found(self.review(ARTICLE.replace("| Locking |", "| Blocking |"))),
        )

    def test_any_change_reopens_reviewed_text(self) -> None:
        item = next(i for i in read_plan(ARTICLE.encode()) if SENTENCE in i.text)
        bindings = [BINDINGS[0] | {"reviewed_digest": item.digest}, *BINDINGS[1:]]
        document = evidence(bindings=bindings)
        self.assertEqual(self.found(self.review(document=document)), set())
        changed = ARTICLE.replace("In most runs, Tidewheel", "In most runs, the Tidewheel")
        self.assertEqual(self.found(self.review(changed, document)), {("TEXT_CHANGED", "")})


class Omissions(Base):
    def test_required_uncertainty_disclosure_is_open_when_omitted(self) -> None:
        facts = [fact("tide-median", uncertainty_required=True), *FACTS[1:]]
        report = self.review(document=evidence(facts=facts))
        self.assertIn(("UNCERTAINTY_UNSTATED", ""), self.found(report))

    def test_what_a_reader_needs(self) -> None:
        for old, new, code in (
            ("under partial synchrony", "as usual", "ASSUMPTION_UNSTATED"),
            ("ms on four\nservers", "ms", "POPULATION_UNSTATED"),
            ("Two Tidewheel runs\ndid not finish.", "", "MISSING_CASES_UNSTATED"),
            ("That covers 38 of 40 runs", "That covers 38 runs", "DENOMINATOR_UNSTATED"),
        ):
            with self.subTest(code):
                self.assertIn(old, ARTICLE)
                self.assertIn((code, ""), self.found(self.review(ARTICLE.replace(old, new))))

    def test_negation_and_disagreement_go_to_a_person(self) -> None:
        one = compare("It does not lower latency.", self.fact())
        self.assertIn("FACTCHECK_NEGATION", {f.code for f in one})
        self.assertIn(
            "FACTCHECK_NEGATION", {f.code for f in compare("It never fails.", self.fact())}
        )
        disputed = [fact("tide-median", contradicts=["other-run"]), *FACTS[1:]]
        codes = {c for c, _ in self.found(self.review(document=evidence(facts=disputed)), "high")}
        self.assertEqual(codes, {"SOURCES_DISAGREE"})

    def fact(self, **changes: Any) -> Any:
        rights = SnapshotPolicy(policy())
        reader = Evidence(DirectoryResolver(self.folder()), rights, rights.revision, AS_OF)
        return reader.fact(fact("one", **changes))

    def test_percentages_come_from_the_counts(self) -> None:
        one = self.fact(pointer="/tide/finished", denominator_pointer="/tide/started", value="38",
                        denominator="40", unit="runs", population=[], assumptions=[])  # fmt: skip
        self.assertEqual([(f.question, f.code) for f in compare("95% of 40 runs finished.", one)],
                         [("value", None), ("denominator", None)])  # fmt: skip
        self.assertIn("FACTCHECK_VALUE_DIFFERS", {f.code for f in compare("91% of 40.", one)})

    def test_a_statistical_claim_needs_the_statistics_area(self) -> None:
        changed = ARTICLE.replace("had a lower", "had a significantly lower")
        document = evidence(bindings=[bind("sentence", "median latency of", "tide-median")])
        self.assertIn(("STATISTICS_UNAVAILABLE", ""), self.found(self.review(changed, document)))

        for verdict, outcome, code in (
            ("PASS", "SUPPORTED", None),
            ("PASS", "REFUTED", "STATISTICS_UNSUPPORTED"),
            ("PASS", "INCONCLUSIVE", "STATISTICS_UNSUPPORTED"),
            ("FAIL", "NOT_EVALUABLE", "STATISTICS_UNAVAILABLE"),
            ("UNKNOWN", "SUPPORTED", "STATISTICS_UNAVAILABLE"),
        ):
            with self.subTest(outcome):
                body = {"schema_version": "1.0", "verdict": verdict, "outcome": outcome}
                name = digest_object("statistics.assessment", body)
                document["facts"] = [fact("tide-median", assessment=name)]
                known = Assessments([body | {"assessment_digest": name}])
                found = self.found(self.review(changed, document, validator=known))
                self.assertEqual(found, {(code, "")} if code else set())
                edited = Assessments([body | {"assessment_digest": name, "outcome": "SUPPORTED "}])
                found = self.found(self.review(changed, document, validator=edited))
                self.assertEqual(found, {("STATISTICS_UNAVAILABLE", "")})


class Abstention(Base):
    def test_numeric_suffixes_do_not_hide_incompatible_units_or_magnitudes(self) -> None:
        for statement, fields, code in (
            (
                "It sent 38%.",
                {"pointer": "/tide/finished", "value": "38", "unit": "runs"},
                "UNIT_DIFFERS",
            ),
            (
                "It fell by 38%.",
                {"pointer": "/tide/finished", "value": "38", "unit": "percentage points"},
                "UNIT_DIFFERS",
            ),
            ("Latency was 41.25%.", {}, "UNIT_DIFFERS"),
            (
                "It sent 38 million.",
                {"pointer": "/tide/finished", "value": "38", "unit": None},
                "SCALE_DIFFERS",
            ),
            (
                "It sent 38 MB/s, or 38 Mb.",
                {"pointer": "/tide/finished", "value": "38", "unit": "MB"},
                "UNIT_DIFFERS",
            ),
        ):
            with self.subTest(statement=statement):
                one = fact("one", population=[], assumptions=[]) | fields
                bundle = evidence(
                    facts=[one], bindings=[bind("sentence", statement[:-1], "one")], figures=[]
                )
                result = self.review(statement + "\n", bundle)
                self.assertIn(code, {q for q, _ in self.found(result)})
                for item in result["queue"]:
                    self.assertEqual(
                        item["observed"]["source_span_digest"], digest_bytes(statement.encode())
                    )
        self.assertIn(
            ("UNBOUND", ""),
            {
                (q["code"].removeprefix("FACTCHECK_"), q["observed"]["name"])
                for q in self.review(
                    "It took 97ms.\n", evidence(bindings=[], facts=[], figures=[])
                )["queue"]
            },
        )
        column = '| Median (ms) |\n|---|\n| 41.25 days |\n{: data-result-table="synthetic"}\n'
        as_fact = evidence(
            facts=[fact("one")], bindings=[bind("table_cell", "synthetic/1/1", "one")], figures=[]
        )
        self.assertIn(("UNIT_DIFFERS", "synthetic/1/1"), self.found(self.review(column, as_fact)))

    def test_anchor_without_actual_value_keeps_review_open(self) -> None:
        sentence = "Tidewheel took 97 ms and always wins"
        for names, facts in (([], []), (["empty"], [fact("empty", value=None, pointer=None)])):
            result = self.review(
                sentence + ".\n",
                evidence(facts=facts, bindings=[bind("sentence", sentence, *names)], figures=[]),
            )
            self.assertIn(("EVIDENCE_MISSING", ""), self.found(result))
        one = fact("one", population=[], assumptions=[])
        negated = "It did not take 41.25 ms"
        result = self.review(
            negated + ".\n",
            evidence(facts=[one], bindings=[bind("sentence", negated, "one")], figures=[]),
        )
        self.assertEqual(self.found(result), {("NEGATION", "")})
        self.assertEqual(result["passed"], [])

    def test_invalid_or_unpinned_numbers_never_pass(self) -> None:
        for fields, code in (
            ({"pointer": None, "value": "97"}, "EVIDENCE_MISSING"),
            ({"pointer": "tide/median_ms"}, "EVIDENCE_MISSING"),
            ({"denominator": "44", "denominator_pointer": None}, "EVIDENCE_MISSING"),
            (
                {"pointer": None, "denominator": "44", "denominator_pointer": "/tide/started"},
                "EVIDENCE_STALE",
            ),
        ):
            result = self.review(
                document=evidence(facts=[fact("tide-median", **fields), *FACTS[1:]])
            )
            self.assertIn((code, ""), self.found(result))
            self.assertFalse(
                any(row["expected"]["fact_id"] == "tide-median" for row in result["passed"])
            )

        for content in (
            b'{"tide":{"median_ms":41.25,"median_ms":41.25}}',
            b"[" * 1700 + b"]" * 1700,
        ):
            one = fact("tide-median", source=source("result.json", content))
            result = self.review(
                document=evidence(facts=[one], bindings=BINDINGS[:1], figures=[]),
                **{"result.json": content},
            )
            self.assertIn(("EVIDENCE_MISSING", ""), self.found(result))
        self.assertReason("LOCATOR_INVALID", read_plan, b"\xff")
        sentence = "It waited " + "9" * 36 + "ms"
        report = self.review(
            sentence + ".\n",
            evidence(
                facts=[fact("one", population=[], assumptions=[])],
                bindings=[bind("sentence", sentence, "one")],
                figures=[],
            ),
        )
        self.assertTrue(report["queue"])

    def test_missing_or_stale_evidence_compares_nothing(self) -> None:
        nothing = {"schema_version": "1.0", "project": "onconsensus", "rules": []}
        wrong = evidence(facts=[fact("tide-median", pointer="/tide/none"), *FACTS[1:]])
        old = evidence(facts=[fact("tide-median", value="39"), *FACTS[1:]])
        for name, code, result in (
            ("no permission", "EVIDENCE_MISSING", self.review(rules=nothing)),
            ("no field", "EVIDENCE_MISSING", self.review(document=wrong)),
            ("no fact", "EVIDENCE_MISSING", self.review(document=evidence(facts=FACTS[1:]))),
            ("changed file", "EVIDENCE_STALE", self.review(**{"result.json": RESULT + b"\n"})),
            ("old value", "EVIDENCE_STALE", self.review(document=old)),
        ):
            with self.subTest(name):
                self.assertIn((code, ""), self.found(result))
                about = [p for p in result["passed"] if p["expected"]["fact_id"] == "tide-median"]
                self.assertEqual(about, [])

    def test_a_lost_anchor(self) -> None:
        self.assertIn(
            ("ANCHOR_LOST", SENTENCE),
            self.found(self.review(ARTICLE.replace(SENTENCE, "It had a lower"))),
        )
        self.assertIn(("ANCHOR_LOST", SENTENCE),
                      self.found(self.review(ARTICLE + f"\n{SENTENCE} cost.\n")))  # fmt: skip

    def test_a_picture_that_cannot_be_read(self) -> None:
        for data in (b"\x89PNG", b'<!DOCTYPE svg [<!ENTITY a "b">]><svg/>', b"<html/>"):
            document = evidence()
            document["figures"][0]["source"] = source("latency.svg", data)
            self.assertIn(
                ("FIGURE_UNREADABLE", "images/latency.svg"),
                self.found(self.review(document=document, **{"latency.svg": data})),
            )

    def test_unbound_statements_stay_in_the_queue(self) -> None:
        result = self.review(ARTICLE + "\nEvery node agrees. \\(n > 3f\\)\n")
        codes = [q["code"] for q in result["queue"] if q["severity"] == "low"]
        self.assertIn("FACTCHECK_EQUATION", codes)
        self.assertIn(22, [q["observed"]["start_line"] for q in result["queue"]
                           if q["code"] == "FACTCHECK_UNBOUND"])  # fmt: skip


class CommandLine(Base):
    def test_committed_fixture_and_replay(self) -> None:
        self.assertEqual(read_tree(FOLDER), files())
        args = ("factcheck", "review", str(FOLDER / "article.md"), str(FOLDER / "evidence.json"),
                "--policy", str(FOLDER / "policy.json"), "--as-of", AS_OF)  # fmt: skip
        first = run_cli(*args)
        self.assertEqual(first, run_cli(*args))
        self.assertEqual((first[0], first[1]["article"]), (4, digest_bytes(ARTICLE.encode())))
        folder = self.folder(**{"article.md": ARTICLE.replace("41 ms", "97 ms").encode()})
        code, _ = run_cli("factcheck", "review", str(folder / "article.md"), *args[3:])
        self.assertEqual(code, 3)

    def test_what_a_binding_covers(self) -> None:
        claims = {
            "schema_version": 2, "study": "tern", "article_slug": "tern-ballots", "prefix": "tern",
            "status": "bound", "primary": [], "tables": {},
            "claims": {
                "kept": {"type": "ratio", "field": "kept", "denominator": "all", "unit": "ballots",
                         "display": {"template": "{value} {unit}"}, "uses": {"body": 1}},
            },
        }  # fmt: skip
        body = '\nIn every trial <span data-result="tern:kept">3 ballots</span> stayed. We ran 9.\n'
        path = "_posts/2026-01-01-tern-ballots.md"
        site = SITE | {path: SITE[path] + body, "methodology/tern/claims.json": json.dumps(claims)}
        result = coverage(Repository(self, site).index(), "tern")
        claim = result["claims"][0]
        self.assertEqual(claim["covers"], ["unit", "value"])
        self.assertEqual(claim["recorded_but_not_shown"], ["denominator"])
        self.assertEqual([p["open"] for p in claim["places"]], [["scope"]])
        self.assertEqual(len(result["unmarked_sentences_with_numbers"]), 1)
        self.assertReason("FACTCHECK_EVIDENCE_MISSING", coverage, Repository(self).index(), "x")

    def test_both_rounding_rules_are_accepted(self) -> None:
        origin = SourceRef.from_dict(source("result.json", RESULT))
        shown = Fact(
            "one", origin, "", Decimal("0.125"), "", None, None, None, None, None, (), (), ()
        )
        for text, code in (("0.12", None), ("0.13", None), ("0.14", "FACTCHECK_VALUE_DIFFERS")):
            self.assertEqual([f.code for f in compare(text, shown)], [code])


if __name__ == "__main__":
    unittest.main()
