"""The whole invented study: a change at any step has to show up later."""

from __future__ import annotations

from typing import Any

import oc_testing
from editions import releases
from manifest import archive
from replication import attempts, chain


def codes(document: dict[str, Any]) -> set[str]:
    return {f["code"] for f in document["findings"] if f["code"] and f["required"]}


class ChainTest(oc_testing.Case):
    def test_example_matches_its_generator(self) -> None:
        self.assertEqual(oc_testing.read_tree(chain.FIXTURE), chain.fixture())

    def test_one_study_from_protocol_to_replication(self) -> None:
        found = chain.Chain().build()
        for name in ("1-protocol", "3-accounting", "4-manifest", "5-assessment", "6-edition"):
            self.assertEqual(found[name]["verdict"], "PASS", name)
        # Each record names the one before it.
        protocol, edition, source = found["1-protocol"], found["6-edition"], found["7-source"]
        self.assertEqual(found["2-case-ledger"]["plan_digest"], protocol["digest"])
        self.assertEqual(edition["protocol"]["digest"], protocol["digest"])
        self.assertEqual(edition["result"]["digest"], found["4-manifest"]["observation"]["digest"])
        self.assertEqual(source["result_digest"], edition["result"]["digest"])
        self.assertEqual(
            source["evidence"],
            [found["4-manifest"]["manifest_digest"], found["5-assessment"]["assessment_digest"]],
        )
        cited = {
            edge["to"]["digest"]
            for edge in found["10-lineage"]["edges"]
            if edge["from"]["digest"] == found["10-lineage"]["source_digest"]
            and edge["relationship"] == "cites"
        }
        self.assertEqual(cited, set(source["evidence"]))
        # Eight tosses decide nothing, and publication does not change that.
        self.assertEqual(found["5-assessment"]["outcome"], "INCONCLUSIVE")
        self.assertEqual((edition["state"], edition["label"]["holds"]), ("released", True))
        self.assertEqual(source["conclusion"], "INCONCLUSIVE")
        # The attempt that disagrees is as visible as the confirmed one.
        standings = [entry["standing"] for entry in found["9-history"]["entries"]]
        self.assertEqual(standings, ["DISAGREEMENT", "CONFIRMED_REPLICATION"])

    def test_no_step_confirms_the_next(self) -> None:
        run = chain.Chain()
        run.confirmed = False
        found = run.build()
        self.assertEqual(found["6-edition"]["state"], "released")
        self.assertEqual(found["7-source"]["ci_conclusion"], "success")
        standings = {entry["standing"] for entry in found["9-history"]["entries"]}
        self.assertEqual(standings, {"DISAGREEMENT", "AWAITING_CONFIRMATION"})

    def test_changed_protocol(self) -> None:
        run = chain.Chain()
        changed = run.editions.site.protocol | {"multiplicity": "decided later"}
        run.changes[chain.PROTOCOL] = archive.pretty(changed)
        found = run.build()
        self.assertIn("EDITIONS_PROTOCOL_CHANGED", codes(found["6-edition"]))
        self.assertIs(found["6-edition"]["label"]["holds"], False)
        self.assertNotEqual(found["4-manifest"]["verdict"], "PASS")

    def test_lost_case(self) -> None:
        run = chain.Chain()
        run.changes[archive.LEDGER] = archive.jsonl(archive.ledger_rows()[:-1])
        found = run.build()
        self.assertIs(found["3-accounting"]["sweep_complete"], False)
        self.assertEqual(found["7-source"]["cases"]["missing"], ["t8"])
        for report in found["8-reports"]:
            self.assertIn("REPLICATION_SOURCE_INCOMPLETE", codes(report))
        standings = {entry["standing"] for entry in found["9-history"]["entries"]}
        self.assertEqual(standings, {"INVALID"})

    def test_article_changed_after_release(self) -> None:
        run = chain.Chain()
        run.changes[f"_drafts/{chain.STUDY}.md"] = b"a stronger claim\n"
        edition = run.build()["6-edition"]
        self.assertEqual(codes(edition), {"EDITIONS_STALE", "EDITIONS_LABEL_UNSUPPORTED"})

    def test_review_of_another_version(self) -> None:
        run = chain.Chain()
        run.reviewed_digest = attempts.digest("another edition")
        kinds = {a["kind"] for a in run.build()["6-edition"]["approvals"]}
        self.assertNotIn("scientific_review", kinds)
        kinds = {a["kind"] for a in chain.Chain().build()["6-edition"]["approvals"]}
        self.assertIn("scientific_review", kinds)

    def test_example_names_no_release_of_a_publication_issue(self) -> None:
        edition = chain.Chain().build()["6-edition"]
        self.assertEqual(edition["release"]["expected_tag"], releases.TAG)
        self.assertEqual([i["tag"] for i in edition["publication_issues"]], ["edition-3"])
