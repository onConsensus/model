import itertools
import unittest
from typing import Any
from unittest.mock import patch

from evaluation import bundles as evaluation_bundles
from gap.bundles import failure, mixed, name, observations
from oc.core.canonical import pretty
from oc.evaluation.harness import Gateway, Response, run
from oc.evaluation.mock import Lookup, responder
from oc.evaluation.report import aggregate, score_submission
from oc.evaluation.suite import KeyStore, Suite
from oc.gap.analysis import REPAIRS, STAGES, analyse, attribute, observe
from oc.gap.reasons import GapReason as R
from oc_testing import Case, run_cli


class Handed(Lookup):
    """The lookup system in a second run, with the required sources read first."""

    def __init__(self, keys: KeyStore, *, hand: bool = True, crash: bool = False) -> None:
        self._keys, self._hand, self._crash = keys, hand, crash

    def respond(self, view: dict[str, Any], gateway: Gateway) -> Response:
        if self._hand:
            for item in self._keys.get(view["case_id"])["required_evidence"]:
                gateway.read(item["source_id"])
        if self._crash:
            raise RuntimeError
        if self._hand:
            return super().respond(view, gateway)
        inner = Gateway(gateway._case, gateway._suite)
        return super().respond(view, inner)  # answers, but not from recorded evidence


class Attribution(Case):
    def test_the_first_fault_counts(self) -> None:
        for early, late in itertools.combinations(STAGES, 2):
            stages = dict.fromkeys(STAGES, "OK") | {early: "FAULT", late: "FAULT"}
            self.assertEqual(attribute(stages), (early, None))
            stages[early] = "UNKNOWN"
            self.assertEqual(attribute(stages), ("unattributed", early))
            stages |= {early: "FAULT", late: "UNKNOWN"}
            self.assertEqual(attribute(stages), (early, None))

    def test_nothing_defaults_to_reasoning(self) -> None:
        for state in ("OK", "UNKNOWN"):
            self.assertEqual(attribute(dict.fromkeys(STAGES, state))[0], "unattributed")

    def test_clusters(self) -> None:
        analysis = analyse(mixed())
        self.assertEqual(pretty(analysis), pretty(analyse(mixed())))
        found = {item["stage"]: item for item in analysis["clusters"]}
        self.assertEqual(
            {stage: item["failures"] for stage, item in found.items()},
            {"parsing": 1, "retrieval": 12, "reasoning": 4, "unattributed": 1},
        )
        self.assertEqual(found["retrieval"]["repairs"], ["retrieval_improvement"])
        self.assertEqual(found["reasoning"]["repairs"][0], "workflow_change")
        self.assertEqual(found["unattributed"]["repairs"], [])
        self.assertFalse(found["parsing"]["repeated"])
        self.assertEqual(analysis["unknown_stages"], [{"stage": "retrieval", "failures": 1}])

    def test_every_stage_has_a_repair(self) -> None:
        self.assertEqual(set().union(*REPAIRS.values()), set(STAGES))

    def test_variants_of_one_study_are_not_a_repetition(self) -> None:
        same = [failure(n, "retrieval", study_digest=name("one study")) for n in range(9)]
        cluster = analyse(observations(same))["clusters"][0]
        self.assertEqual((cluster["failures"], cluster["repeated"]), (9, False))

    def test_refused_input(self) -> None:
        for split in ("qualification", "reserve"):
            held_out = observations([failure(1, "retrieval")], split=split)
            self.assertReason(R.GAP_HELD_OUT, analyse, held_out)
        twice = [failure(1, "retrieval"), failure(1, "reasoning")]
        self.assertReason(R.GAP_DOCUMENT_INVALID, analyse, observations(twice))
        self.assertReason(
            R.GAP_DOCUMENT_INVALID, analyse, observations([failure(1, "parsing")], cases=0)
        )


class Observe(Case):
    """From a scored run on the public suite to stages."""

    suite: Suite
    keys: KeyStore

    @classmethod
    def setUpClass(cls) -> None:
        cls.suite = Suite.load(evaluation_bundles.ROOT)
        cls.keys = KeyStore(evaluation_bundles.ROOT / "keys", cls.suite)

    def scored(self, route: str) -> tuple[dict[str, Any], dict[str, Any]]:
        submission = run(self.suite, responder(route, self.suite, self.keys))
        return submission, score_submission(self.suite, self.keys, submission)

    def clusters(self, observed: Any) -> dict[str, int]:
        return {item["stage"]: item["failures"] for item in analyse(observed)["clusters"]}

    def test_a_system_that_reads_nothing_has_a_retrieval_fault(self) -> None:
        observed = observe(self.suite, self.keys, *self.scored("always_abstain"))
        self.assertEqual((observed["cases"], len(observed["failures"])), (36, 29))
        found = self.clusters(observed)
        self.assertEqual(max(found, key=lambda stage: found[stage]), "retrieval")
        self.assertNotIn("reasoning", found)

    def test_reasoning_needs_a_second_run(self) -> None:
        submission, report = self.scored("deterministic_lookup")
        alone = observe(self.suite, self.keys, submission, report)
        self.assertEqual(self.clusters(alone), {"unattributed": 19, "verification": 6})
        second = run(self.suite, Handed(self.keys))
        informed = observe(self.suite, self.keys, submission, report, self.pair(second))
        self.assertGreater(self.clusters(informed)["reasoning"], 0)
        self.assertReason(
            R.GAP_DOCUMENT_INVALID,
            observe, self.suite, self.keys, submission, report, (submission, report),
        )  # fmt: skip

    def pair(self, submission: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        return submission, score_submission(self.suite, self.keys, submission)

    def test_a_second_run_without_a_usable_answer_says_nothing(self) -> None:
        submission, report = self.scored("deterministic_lookup")
        for broken in (Handed(self.keys, crash=True), Handed(self.keys, hand=False)):
            second = self.pair(run(self.suite, broken))
            found = observe(self.suite, self.keys, submission, report, second)
            self.assertEqual(self.clusters(found), {"unattributed": 19, "verification": 6})

    def test_cli_will_not_open_cases_from_a_held_out_manifest(self) -> None:
        root = self.tempdir()
        (root / "suite.json").write_text('{"split":"qualification"}', encoding="utf-8")
        with patch("oc.gap.cli.Case.from_dict") as opened:
            code, output = run_cli("gap", "observe", str(root), str(root / "submission.json"))
        opened.assert_not_called()
        self.assertEqual((code, output["error"]["code"]), (3, R.GAP_HELD_OUT))

    def test_broken_run_is_an_execution_fault(self) -> None:
        submission, _ = self.scored("deterministic_lookup")
        submission["responses"] = submission["responses"][:-1]
        report = score_submission(self.suite, self.keys, submission)
        found = self.clusters(observe(self.suite, self.keys, submission, report))
        self.assertEqual(found["execution"], 1)

    def test_only_matching_full_reports(self) -> None:
        submission, report = self.scored("deterministic_lookup")
        other_submission, other = self.scored("always_abstain")
        for arguments in (
            (submission, aggregate(report)),  # no single results
            (other_submission, report),
            (submission, report, (other_submission, other)),  # another system
            (submission, report, (submission, other)),
        ):
            self.assertReason(R.GAP_DOCUMENT_INVALID, observe, self.suite, self.keys, *arguments)


if __name__ == "__main__":
    unittest.main()
