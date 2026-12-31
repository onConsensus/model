"""Histories: failures stay visible, and only a person confirms a replication."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import oc_testing
from oc.core.canonical import digest_object, pretty
from oc.editions.decisions import SnapshotRegistry
from oc.replication.history import history, standing
from replication import attempts
from review.ledgers import Ledger, receipt


def registry(*decisions: dict[str, Any]) -> SnapshotRegistry:
    return SnapshotRegistry({"schema_version": "1.0", "decisions": list(decisions)})


class HistoryTest(oc_testing.Case):
    def standings(self, *reports: dict[str, Any], **options: Any) -> dict[str, str]:
        found = history(attempts.source(), reports, as_of=attempts.AS_OF, **options)
        return {entry["attempt_id"]: entry["standing"] for entry in found["entries"]}

    def test_failed_attempts_stay_beside_the_source(self) -> None:
        reports = [p.report() for p in (attempts.incomplete(), attempts.failed(), attempts.pair())]
        confirmed = registry(attempts.confirmation(reports[2]))
        expected = {
            "replication-1": "CONFIRMED_REPLICATION",
            "replication-2": "DISAGREEMENT",
            "replication-3": "INCOMPLETE",
        }
        self.assertEqual(self.standings(*reports, registry=confirmed), expected)
        one = history(attempts.source(), reports, as_of=attempts.AS_OF, registry=confirmed)
        other = history(attempts.source(), reports[::-1], as_of=attempts.AS_OF, registry=confirmed)
        self.assertEqual(one, other)
        self.assertEqual(one["verdict"], "PASS")
        self.assertEqual(one["counts"], dict.fromkeys(sorted(expected.values()), 1))

    def test_confirmation(self) -> None:
        report = attempts.pair().report()
        name, waiting = report["attempt_id"], "AWAITING_CONFIRMATION"
        good = attempts.confirmation(report)
        self.assertEqual(self.standings(report), {name: waiting})
        self.assertEqual(
            self.standings(report, registry=registry(good)), {name: "CONFIRMED_REPLICATION"}
        )
        for change in (
            {"decision_type": "editorial_acceptance"},
            {"decision_type": "release"},
            {"subject_digest": attempts.failed().report()["report_digest"]},
            {"identity_ref": attempts.AUTHOR},
            {"identity_ref": attempts.OTHER},
            {"role": "editor"},
            {"decided_at": "2026-02-02T00:00:00Z"},
            {"decided_at": "2026-04-01T00:00:00Z"},
        ):
            found = self.standings(report, registry=registry(good | change))
            self.assertEqual(found, {name: waiting}, change)

    def test_source_agent_and_its_controller_cannot_confirm(self) -> None:
        pair = attempts.pair()
        pair.source["operator"] = attempts.AGENT
        report = pair.seal().report()
        self.assertEqual(report["verdict"], "PASS")
        self.assertIn(attempts.AGENT["identity_ref"], report["next_reviewer"]["must_not_be"])
        for name in (attempts.AGENT["identity_ref"], attempts.AUTHOR, attempts.OTHER):
            decisions = registry(attempts.confirmation(report, name))
            status, _ = standing(report, decisions, attempts.AS_OF)
            self.assertEqual(status, "AWAITING_CONFIRMATION", name)
        decisions = registry(attempts.confirmation(report))
        self.assertEqual(standing(report, decisions, attempts.AS_OF)[0], "CONFIRMED_REPLICATION")

    def test_old_report_stays_visible_until_compared_again(self) -> None:
        body = attempts.pair().report()
        body.pop("report_digest")
        body.pop("lineage")
        old = body | {"report_digest": digest_object("replication.report", body)}
        self.assertEqual(
            self.standings(old, registry=registry(attempts.confirmation(old))),
            {"replication-1": "AWAITING_CONFIRMATION"},
        )

    def test_command_accepts_a_review_ledger_verifier(self) -> None:
        report = attempts.pair().report()
        subject, kind, verifier = (
            report["report_digest"],
            "replication_confirmation",
            attempts.REVIEWER,
        )
        ledger = Ledger().person(verifier, "verifier").person(attempts.AUTHOR, "author")
        ledger.subject(subject).contribution(attempts.AUTHOR, "author", digest=subject)
        ledger.add(
            "assignment",
            assignment_id="synthetic-assignment",
            subject_digest=subject,
            decision_type=kind,
            identity_ref=verifier,
        )
        at = "2026-02-10T00:00:00Z"
        decision = receipt(
            verifier, kind, at=at, subject_digest=subject, evidence=[report["attempt_digest"]]
        )
        ledger.add("receipt", at, **decision)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic-review.json"
            path.write_text(pretty(ledger.document), encoding="utf-8")
            code, result = oc_testing.run_cli(
                "replication",
                "history",
                str(attempts.FIXTURE / "source.json"),
                str(attempts.FIXTURE / "agrees/report.json"),
                "--review-ledger",
                str(path),
                "--as-of",
                attempts.AS_OF,
            )
        self.assertEqual((code, result["counts"]), (0, {"CONFIRMED_REPLICATION": 1}))

    def test_a_registry_that_answers_for_another_report(self) -> None:
        report = attempts.pair().report()
        wrong = registry(attempts.confirmation(attempts.failed().report()))

        class Careless:
            def decisions(self, subject_digest: str, as_of: str) -> Any:
                return wrong._decisions

        found = self.standings(report, registry=Careless())
        self.assertEqual(found, {"replication-1": "AWAITING_CONFIRMATION"})

    def test_confirmation_cannot_lift_anything_else(self) -> None:
        unauthorized = attempts.pair()
        unauthorized.authorization = None
        for report, expected in (
            (attempts.pair("SAME_SOURCE_REPLAY").report(), "NOT_A_REPLICATION"),
            (attempts.pair("ALTERNATIVE_IMPLEMENTATION").report(), "NOT_A_REPLICATION"),
            (attempts.pair("INDEPENDENT_RECOUNT").report(), "NOT_A_REPLICATION"),
            (attempts.pair("FRESH_REPEAT").report(), "NOT_A_REPLICATION"),
            (attempts.failed().report(), "DISAGREEMENT"),
            (attempts.incomplete().report(), "INCOMPLETE"),
            (unauthorized.report(), "INVALID"),
        ):
            found = self.standings(report, registry=registry(attempts.confirmation(report)))
            self.assertEqual(list(found.values()), [expected])

    def test_altered_report(self) -> None:
        report = attempts.failed().report()
        report["outcome"] = "AGREES"
        self.assertReason("REPLICATION_REPORT_ALTERED", self.standings, report)

    def test_unrelated_and_repeated_reports(self) -> None:
        report = attempts.pair().report()
        body = {k: v for k, v in report.items() if k != "report_digest"}
        body["source_digest"] = attempts.digest("another source")
        other = body | {"report_digest": digest_object("replication.report", body)}
        found = history(attempts.source(), [other], as_of=attempts.AS_OF)
        self.assertEqual((found["verdict"], found["entries"]), ("FAIL", []))
        found = history(attempts.source(), [report, report], as_of=attempts.AS_OF)
        self.assertEqual(
            [f["code"] for f in found["findings"] if f["code"]], ["REPLICATION_ATTEMPT_REPEATED"]
        )

    def test_unreported_requests(self) -> None:
        done, silent = attempts.pair(), attempts.failed()
        found = history(
            attempts.source(),
            [done.report()],
            as_of=attempts.AS_OF,
            requests=[done.request, silent.request],
        )
        self.assertEqual(found["unreported_requests"], [silent.attempt["request_digest"]])
        self.assertEqual(found["verdict"], "PASS")
        self.assertIn("REPLICATION_UNREPORTED", [f["code"] for f in found["findings"]])
        other = done.request | {"target": attempts.digest("another source")}
        found = history(attempts.source(), [], as_of=attempts.AS_OF, requests=[other])
        self.assertEqual((found["verdict"], found["unreported_requests"]), ("FAIL", []))

    def test_command(self) -> None:
        folder = attempts.FIXTURE
        names = ("agrees", "disagrees", "incomplete")
        reports = [str(folder / name / "report.json") for name in names]
        code, found = oc_testing.run_cli(
            *("replication", "history", str(folder / "source.json"), *reports),
            *("--decisions", str(folder / "decisions.json"), "--as-of", attempts.AS_OF),
            *("--request", str(folder / "agrees" / "request.json")),
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            found["counts"], {"CONFIRMED_REPLICATION": 1, "DISAGREEMENT": 1, "INCOMPLETE": 1}
        )
        self.assertReason("INVALID_TIMESTAMP", history, attempts.source(), [], as_of="today")
