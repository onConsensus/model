from gap.bundles import body, documents, mixed, name
from oc.core.canonical import pretty
from oc.gap.analysis import seal
from oc.gap.comparison import measure
from oc.gap.reasons import GapReason as R
from oc.gap.research import assess_trial, roadmap
from oc_testing import Case, run_cli, write_tree


class Research(Case):
    def test_public_diagnosis_keeps_symptoms_separate_from_root_stage(self) -> None:
        observations = mixed()
        first = observations["failures"][0]
        first["symptoms"] = ["mathematics_unverified"]
        found = roadmap(observations)
        rows = {row["stage"]: row for row in found["work"]}
        self.assertEqual(rows["retrieval"]["symptoms"], {"mathematics_unverified": 1})
        self.assertEqual(rows["retrieval"]["arms"], ["frozen_foundation", "retrieval_only"])
        self.assertEqual(rows["retrieval"]["next"], "FREEZE_COMPARISON")
        self.assertFalse(found["grants_execution"])
        self.assertReason(R.GAP_HELD_OUT, roadmap, observations | {"split": "reserve"})

    def test_positive_effect_and_exact_study_test(self) -> None:
        protocol, trial = documents(basis="MEASURED")
        report = assess_trial(protocol, trial)
        self.assertEqual(report["outcome"], "REVIEW_COMPARISON")
        self.assertEqual(report["verified_gain_ppm"], 750_000)
        self.assertEqual(report["sign_test_p_ppm"], 31_250)  # 2 / 2**6
        self.assertEqual(report["positive_studies"], 6)
        self.assertFalse(report["grants_execution"])

    def test_many_cases_from_one_study_are_not_independent_replications(self) -> None:
        protocol, trial = documents(1, basis="MEASURED", per_study=64)
        report = assess_trial(protocol, trial)
        self.assertEqual(report["planned_pairs"], 64)
        self.assertEqual(report["sign_test_p_ppm"], 1_000_000)
        self.assertIn("TOO_FEW_STUDIES", report["reason_codes"])
        self.assertEqual(report["outcome"], "NO_DECISION")

    def test_measured_adaptation_cannot_advance_here(self) -> None:
        protocol, trial = documents(basis="MEASURED")
        adapted = seal("trial_protocol", body(protocol, "trial_protocol") | {"option": "lora"})
        trial = seal(
            "trial", body(trial, "trial") | {"protocol_digest": adapted["trial_protocol_digest"]}
        )
        report = assess_trial(adapted, trial)
        self.assertEqual(report["outcome"], "NO_DECISION")
        self.assertEqual(report["reason_codes"], ["ADAPTATION_REQUIRES_INDEPENDENT_REVIEW"])

    def test_missing_pairs_have_no_inference(self) -> None:
        protocol, trial = documents()
        incomplete = seal("trial", body(trial, "trial") | {"pairs": trial["pairs"][1:]})
        report = assess_trial(protocol, incomplete)
        self.assertIsNone(report["sign_test_p_ppm"])
        self.assertIsNone(report["verified_gain_ppm"])
        self.assertEqual(report["missing_pairs"], 1)
        self.assertIn("INCOMPLETE_PAIRS", report["reason_codes"])

    def test_equal_verified_counts_cannot_confirm_gain(self) -> None:
        protocol, trial = documents(basis="MEASURED")
        # Six positive and negative case pairs each, all cancelling within their study.
        pairs = [
            pair
            | {
                "outcome": "baseline_only_verified"
                if index % 4 == 1
                else "neither_verified"
                if index % 4 == 2
                else pair["outcome"]
            }
            for index, pair in enumerate(trial["pairs"])
        ]
        comparison = seal(
            "comparison",
            body(trial["comparison"], "comparison")
            | {
                "baseline_only_verified": 6,
                "option_only_verified": 6,
                "neither_verified": 6,
            },
        )
        report = assess_trial(
            protocol,
            seal(
                "trial",
                body(trial, "trial")
                | {
                    "comparison": comparison,
                    "pairs": pairs,
                },
            ),
        )
        self.assertEqual(report["sign_test_p_ppm"], 1_000_000)
        self.assertEqual(report["verified_gain_ppm"], 0)
        self.assertEqual((report["positive_studies"], report["negative_studies"]), (0, 0))
        self.assertEqual(report["reason_codes"], ["GAIN_UNCONFIRMED"])

    def test_stale_protocol_and_misplaced_or_duplicate_cases_fail(self) -> None:
        protocol, trial = documents()
        stale = seal("trial_protocol", body(protocol, "trial_protocol") | {"minimum_studies": 10})
        self.assertReason(R.GAP_COMPARISON_MISMATCH, assess_trial, stale, trial)
        for changed in (
            {"started_at": "2026-01-18T00:00:00Z"},
            {"pairs": [*trial["pairs"], trial["pairs"][0]]},
            {"pairs": [trial["pairs"][0] | {"study_digest": name("unknown")}]},
            {"pairs": [trial["pairs"][0] | {"outcome": "baseline_only_verified"}]},
        ):
            with self.subTest(changed=changed):
                self.assertReason(
                    R.GAP_COMPARISON_MISMATCH,
                    assess_trial,
                    protocol,
                    seal("trial", body(trial, "trial") | changed),
                )

    def test_verified_counts_cannot_exceed_scorable_attempts(self) -> None:
        _, trial = documents()
        comparison = body(trial["comparison"], "comparison")
        for changed in ({"attempted": 23}, {"unscorable": 1}):
            candidate = seal("comparison", comparison | {"option": comparison["option"] | changed})
            self.assertReason(R.GAP_DOCUMENT_INVALID, measure, candidate)

    def test_unmeasured_and_unsafe_arms_fail_closed(self) -> None:
        protocol, trial = documents()
        comparison = body(trial["comparison"], "comparison")
        candidate = comparison["option"] | {
            "critical_failures": 1,
            "citations": 0,
            "supported_citations": 0,
            "peak_memory_bytes": None,
        }
        trial = seal(
            "trial",
            body(trial, "trial")
            | {
                "comparison": seal("comparison", comparison | {"option": candidate}),
            },
        )
        report = assess_trial(protocol, trial)
        self.assertEqual(report["outcome"], "NO_DECISION")
        self.assertEqual(
            report["reason_codes"],
            [
                "NOT_MEASURED",
                "CRITICAL_FAILURE",
                "CITATION_PRECISION_UNKNOWN",
                "RESOURCE_USE_UNKNOWN",
            ],
        )

    def test_cli_and_deterministic_replay(self) -> None:
        root = self.tempdir()
        protocol, trial = documents()
        write_tree(
            root,
            {
                "protocol.json": pretty(protocol).encode(),
                "trial.json": pretty(trial).encode(),
                "observations.json": pretty(mixed()).encode(),
            },
        )
        self.assertEqual(
            run_cli("gap", "roadmap", str(root / "observations.json")), (0, roadmap(mixed()))
        )
        args = ("gap", "trial", str(root / "protocol.json"), str(root / "trial.json"))
        first = run_cli(*args)
        self.assertEqual(first, run_cli(*args))
        self.assertEqual(first, (4, assess_trial(protocol, trial)))
