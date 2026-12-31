"""Lineage keeps disagreements and separates recorded evidence from assumptions."""

from __future__ import annotations

import oc_testing
from oc.core.canonical import canonical_bytes
from oc.replication.compare import record_digest
from oc.replication.history import history
from oc.replication.lineage import lineage
from replication import attempts


class LineageTest(oc_testing.Case):
    def test_graph_keeps_both_conclusions_and_exact_result_digests(self) -> None:
        agree, disagree, partial = (
            p.report() for p in (attempts.pair(), attempts.failed(), attempts.incomplete())
        )
        source = attempts.source()
        graph = lineage(source, [agree, disagree, partial])
        reversed_graph = lineage(source, [partial, disagree, agree])
        self.assertEqual(canonical_bytes(graph), canonical_bytes(reversed_graph))
        self.assertEqual(graph["verdict"], "PASS")
        by_digest = {item["report_digest"]: item for item in graph["comparisons"]}
        contrary = by_digest[disagree["report_digest"]]
        self.assertEqual(contrary["outcome"], "DISAGREES")
        self.assertEqual(
            contrary["conclusion"], {"source": "SUPPORTED", "attempt": "REFUTED", "same": False}
        )
        self.assertEqual(by_digest[partial["report_digest"]]["outcome"], "INCOMPLETE")
        self.assertIn(
            {
                "from": {"digest": disagree["attempt_digest"], "kind": "receipt"},
                "relationship": "records_result",
                "to": {"digest": attempts.failed().attempt["result_digest"], "kind": "artifact"},
            },
            graph["edges"],
        )

    def test_unrelated_report_and_legacy_links(self) -> None:
        report = attempts.pair().report()
        pair = attempts.source_controlled_host()
        graph = lineage(pair.source, [report])
        self.assertEqual((graph["verdict"], graph["comparisons"]), ("FAIL", []))
        self.assertIn("REPLICATION_REPORT_UNRELATED", [item["code"] for item in graph["findings"]])
        body = {
            key: value for key, value in report.items() if key not in ("report_digest", "lineage")
        }
        old = body | {"report_digest": record_digest("report", body)}
        graph = lineage(attempts.source(), [old])
        self.assertEqual((graph["verdict"], len(graph["comparisons"])), ("UNKNOWN", 1))
        self.assertIn("REPLICATION_LINEAGE_MISSING", [item["code"] for item in graph["findings"]])

    def test_command(self) -> None:
        folder = attempts.FIXTURE
        code, graph = oc_testing.run_cli(
            "replication",
            "lineage",
            str(folder / "source.json"),
            str(folder / "disagrees/report.json"),
        )
        self.assertEqual(code, 0)
        self.assertEqual(graph, lineage(attempts.source(), [attempts.failed().report()]))

    def test_source_links_must_match_the_actual_receipt(self) -> None:
        report = attempts.pair().report()
        report.pop("report_digest")
        report["lineage"]["source"]["environment"]["controller"] = "synthetic-unrelated"
        altered = report | {"report_digest": record_digest("report", report)}
        source = attempts.source()
        graph = lineage(source, [altered])
        index = history(source, [altered], as_of=attempts.AS_OF)
        self.assertEqual((graph["verdict"], graph["comparisons"]), ("FAIL", []))
        self.assertEqual((index["verdict"], index["entries"]), ("FAIL", []))
