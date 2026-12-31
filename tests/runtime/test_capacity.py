import json
import unittest
from typing import Any

from oc.core.canonical import digest_bytes, load_file, pretty
from oc.runtime.capacity import percentile, plan_capacity, summarize
from oc.runtime.cli import CANDIDATES
from oc_testing import FIXTURES, Case, run_cli
from runtime.bundles import CELL, PLAN, candidates, documents, sample


def cell(report: dict[str, Any], cell_id: str = CELL) -> dict[str, Any]:
    found: dict[str, Any] = next(c for c in report["cells"] if c["cell_id"] == cell_id)
    return found


class Plan(Case):
    def test_synthetic_files_match_their_generator(self) -> None:
        fixtures = FIXTURES / "runtime"
        for name, value in documents().items():
            self.assertEqual(pretty(value), (fixtures / name).read_text(encoding="utf-8"))
        first = summarize(PLAN, documents()["synthetic-samples.json"])
        second = summarize(PLAN, load_file(fixtures / "synthetic-samples.json"))
        self.assertEqual(pretty(first), pretty(second))
        result = cell(first, "fake.in16384.s1.warm")
        self.assertEqual((result["mismatched_samples"], result["simulated"]), (1, 1))
        self.assertFalse(result["complete"])

    def test_matrix(self) -> None:
        support = {c["input_tokens"]: c["support"] for c in PLAN["cells"]}
        # 16384 + 512 = 16896 fits exactly. 32768 does not.
        self.assertEqual(support, {4096: "CLAIMED", 16384: "CLAIMED", 32768: "UNSUPPORTED"})
        self.assertEqual(len(PLAN["cells"]), 3 * 2 * 2)
        unknown = plan_capacity(candidates(None))
        self.assertEqual({c["support"] for c in unknown["cells"]}, {"UNKNOWN"})

    def test_shipped_candidates_authorize_nothing(self) -> None:
        plan = plan_capacity(load_file(CANDIDATES))
        self.assertEqual(plan, plan_capacity(load_file(CANDIDATES)))
        self.assertEqual(set(plan["consent"].values()), {False})
        self.assertEqual(len({c["cell_id"] for c in plan["cells"]}), 60)
        self.assertEqual(plan["baseline"], "exact_retrieval")
        for kind, workload in (("embedding", "candidate_recall"), ("reranker", "ranking_quality")):
            cells = [c for c in plan["cells"] if kind in c["candidate_id"]]
            self.assertEqual({c["workload"] for c in cells}, {workload})
            self.assertEqual({c["output_limit_tokens"] for c in cells}, {0})

    def test_duplicate_candidate_ids_are_refused(self) -> None:
        data = candidates()
        data["candidates"] *= 2
        self.assertReason("RUNTIME_SAMPLE_INVALID", plan_capacity, data)

    def test_percentiles(self) -> None:
        self.assertEqual(percentile(range(1, 21), 95), 19)
        self.assertIsNone(percentile(range(1, 20), 95))
        self.assertEqual(percentile([3, 1, 2], 50), 2)
        self.assertIsNone(percentile([], 50))


class Report(Case):
    def test_mismatched_prompts_never_complete_a_larger_cell(self) -> None:
        key = "fake.in16384.s1.warm"
        wrong = sample(cell_id=key, prompt_tokens=10)
        valid = sample(cell_id=key, prompt_tokens=16384)
        over_output = valid | {"output_tokens": 513}
        report = summarize(PLAN, [wrong] * 20 + [valid] * 19 + [over_output])
        found = cell(report, key)
        self.assertEqual(
            (found["attempts"], found["succeeded"], found["mismatched_samples"]), (40, 19, 21)
        )
        self.assertFalse(found["complete"])
        self.assertIsNone(found["total_ms"]["p95"])
        self.assertIn(key, report["missing_cells"])
        self.assertIn("RUNTIME_SAMPLE_SHAPE_MISMATCH", report["reason_codes"])
        self.assertTrue(cell(summarize(PLAN, [valid] * 20), key)["complete"])

    def test_embedding_has_no_generation_token_budget(self) -> None:
        data = candidates()
        data["candidates"][0]["kind"] = "embed"
        plan = plan_capacity(data)
        measurement = sample(plan_digest=plan["plan_digest"], output_tokens=0, first_token_ms=None)
        report = summarize(plan, [measurement] * 20)
        self.assertTrue(cell(report)["complete"])
        self.assertEqual(cell(report)["first_token_ms"], {"p50": None, "p95": None})

    def test_complete_cell(self) -> None:
        report = summarize(PLAN, [sample(total_ms=1000 + n) for n in range(20)])
        done = cell(report)
        self.assertTrue(done["complete"])
        self.assertEqual(done["total_ms"], {"p50": 1009, "p95": 1018})
        # Ranked from fast to slow, p95 is the slow tail: 50 tokens in 1018 ms.
        self.assertEqual(done["output_tokens_per_1000s"], {"p50": 49504, "p95": 49115})
        self.assertEqual(done["energy_millijoules"], {"p50": None, "p95": None})
        self.assertNotIn(CELL, report["missing_cells"])
        self.assertIsNone(report["recommendation"])

    def test_nothing_measured(self) -> None:
        report = summarize(PLAN, [])
        self.assertEqual(report["reason_codes"], ["RUNTIME_NOT_MEASURED"])
        # Unsupported cells are not missing: they cannot be run.
        self.assertEqual(len(report["missing_cells"]), 8)

    def test_simulated_samples_never_count(self) -> None:
        done = cell(summarize(PLAN, [sample(basis="SIMULATED")] * 20))
        self.assertEqual((done["attempts"], done["simulated"]), (0, 20))
        self.assertFalse(done["complete"])
        self.assertIsNone(done["total_ms"]["p50"])

    def test_failures_are_kept(self) -> None:
        failed = sample(
            outcome="OUT_OF_MEMORY", first_token_ms=None, total_ms=None, cost_microusd=7,
            peak_memory_bytes=9000, quality_passed=None,
        )  # fmt: skip
        done = cell(summarize(PLAN, [failed, *[sample()] * 19]))
        self.assertEqual((done["attempts"], done["succeeded"]), (20, 19))
        self.assertFalse(done["complete"])
        self.assertEqual((done["max_memory_bytes"], done["cost_microusd"]), (9000, 7))
        self.assertIsNone(
            cell(summarize(PLAN, [sample(), sample(cost_microusd=None)]))["cost_microusd"]
        )

    def test_cold_and_warm_stay_apart(self) -> None:
        cold = "fake.in4096.s1.cold"
        report = summarize(
            PLAN,
            [
                sample(total_ms=10, first_token_ms=5),
                sample(cell_id=cold, total_ms=90, first_token_ms=8),
            ],
        )
        self.assertEqual(cell(report)["total_ms"]["p50"], 10)
        self.assertEqual(cell(report, cold)["total_ms"]["p50"], 90)

    def test_invalid_samples(self) -> None:
        for bad in (
            [sample(plan_digest=digest_bytes(b"other plan"))],
            [sample(cell_id="fake.in32768.s1.warm")],
            [sample(cell_id="unknown")],
            [sample(total_ms=None)],
            [sample(), sample(machine="another")],
            [sample(), sample(artifact_digest=digest_bytes(b"another"))],
        ):
            self.assertReason("RUNTIME_SAMPLE_INVALID", summarize, PLAN, bad)
        changed = PLAN | {"samples_per_cell": 1}
        self.assertReason("RUNTIME_SAMPLE_INVALID", summarize, changed, [])

    def test_command_line(self) -> None:
        root = self.tempdir()
        (root / "plan.json").write_text(json.dumps(PLAN))
        (root / "samples.json").write_text("[]")
        report = ("capacity", "report", str(root / "plan.json"), str(root / "samples.json"))
        self.assertEqual(run_cli(*report)[0], 4)
        self.assertEqual(run_cli(*report), run_cli(*report))
        (root / "samples.json").write_text("{}")
        self.assertEqual(run_cli(*report)[0], 3)
        self.assertEqual(run_cli("capacity", "plan")[0], 0)


if __name__ == "__main__":
    unittest.main()
