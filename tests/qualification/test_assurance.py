import copy
import json
import unittest
from typing import Any

from oc.core.canonical import digest_object
from oc.evaluation.report import _block
from oc.qualification.assurance import RATES, check_inventory, coherent_report
from oc.qualification.documents import seal
from oc.qualification.reasons import QualificationReason as R
from oc_testing import Case
from qualification.bundles import conditions, name


def lineage(split: str, **changes: Any) -> dict[str, Any]:
    item = {
        "item_id": f"synthetic-{split}",
        "split": split,
        "study": f"study-{split}",
        "source_family": f"source-{split}",
        "template_family": f"template-{split}",
        "parent": None,
        "created_at": (
            "2026-01-19T00:00:00Z" if split in ("qualification", "reserve")
            else "2026-01-18T00:00:00Z"
        ),
        "source_digests": [name(f"source {split}")],
        "content_digest": name(f"content {split}"),
        "shingles": [],
    }  # fmt: skip
    return {"schema_version": "1.0", "items": [item | changes]}


def protocol(lineages: dict[str, Any]) -> dict[str, Any]:
    return seal("protocol", {
        "schema_version": "1.0", "conditions": conditions(name("qualification")),
        "baseline_system_digest": name("baseline"),
        "datasets": {
            split: {"artifact_digest": name(split),
                    "lineage_digest": digest_object("evaluation_lineage", document)}
            for split, document in lineages.items()
        },
    })  # fmt: skip


class Inventory(Case):
    def test_audit_uses_bound_metadata_and_emits_counts_without_case_ids(self) -> None:
        splits = ("qualification", "development", "training", "retrieval", "reserve")
        lineages = {split: lineage(split) for split in splits}
        plan = protocol(lineages)
        clean = check_inventory(plan, lineages)
        self.assertEqual(clean["outcome"], "CLEAN")
        reordered = {split: lineages[split] for split in reversed(splits)}
        self.assertEqual(clean, check_inventory(plan, reordered))

        mixed = lineages | {"qualification": lineage(
            "qualification", source_family="source-training",
            source_digests=[name("source retrieval")],
        )}  # fmt: skip
        self.assertReason(R.QUALIFICATION_LEAK_CHECK_MISSING, check_inventory, plan, mixed)
        result = check_inventory(protocol(mixed), mixed)
        self.assertEqual(result["outcome"], "CONTAMINATED")
        self.assertEqual(
            {finding["code"] for finding in result["findings"]},
            {"EVALUATION_SHARED_SOURCE_FAMILY", "EVALUATION_SHARED_SOURCE"},
        )
        self.assertNotIn("synthetic-qualification", json.dumps(result))
        self.assertNotIn("synthetic-training", json.dumps(result))

    def test_matching_hash_of_mislabeled_split_is_refused(self) -> None:
        splits = ("qualification", "development", "retrieval", "reserve")
        lineages = {split: lineage(split) for split in splits}
        stale = copy.deepcopy(lineages)
        stale["reserve"]["items"][0]["split"] = "development"
        self.assertReason(
            R.QUALIFICATION_LEAK_CHECK_MISSING, check_inventory, protocol(stale), stale
        )


class ReportCompatibility(Case):
    def test_current_evaluator_rates_match_qualification(self) -> None:
        block = _block([], [], {})
        self.assertEqual(set(block["rates"]), RATES)
        report = {"overall": block, "families": {}}
        self.assertTrue(coherent_report(report))
        report["overall"]["rates"].pop("answer_coverage")
        self.assertFalse(coherent_report(report))


if __name__ == "__main__":
    unittest.main()
