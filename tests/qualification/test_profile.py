"""Metadata-only fixtures. No records contain prompts, responses or answer keys."""

import copy
import json
from typing import Any

from oc.qualification.documents import seal, suite_plan
from oc.qualification.profile import DIFFICULTY, build_profile, matches_profile
from oc.qualification.reasons import QualificationReason as R
from oc_testing import Case
from qualification.bundles import name
from qualification.test_assurance import lineage, protocol


def invented() -> tuple[dict[str, Any], dict[str, Any]]:
    splits = ("qualification", "reserve", "development", "training", "retrieval")
    documents = {
        split: lineage(split, source_paths=[name(f"path:{split}")],
                       source_revisions=[name(f"revision:{split}")])
        for split in splits
    }  # fmt: skip
    classifications: dict[str, Any] = {"schema_version": "1.0"}
    for split in ("qualification", "reserve"):
        rows, labels = [], []
        for family, spec in suite_plan()["families"].items():
            task_types = [task for task, count in spec["task_types"].items() for _ in range(count)]
            if split == "reserve":
                task_types = task_types[:10]
            for i, task in enumerate(task_types):
                item = f"invented-{split}-{family}-{i}"
                row = lineage(
                    split, item_id=item, study=item, source_family=item, template_family=item,
                    source_digests=[name(item)], content_digest=name(f"content:{item}"),
                    source_paths=[name(f"path:{item}")],
                    source_revisions=[name(f"revision:{item}")],
                )["items"][0]  # fmt: skip
                rows.append(row)
                labels.append(
                    {
                        "item_id": item,
                        "family": family,
                        "task_type": task,
                        "difficulty": DIFFICULTY[i % len(DIFFICULTY)],
                    }
                )
        documents[split]["items"] = rows
        classifications[split] = labels
    return documents, classifications


class Roster(Case):
    def test_profile_only_carries_aggregate_metadata_and_commitments(self) -> None:
        manifests, labels = invented()
        design = protocol(manifests)
        profile, audit = build_profile(design, manifests, labels)
        composition = {family: dict(item) for family, item in profile["qualification"].items()}
        custody = {"composition": composition, "reserve_cases_per_family": 10,
                   "profile_digest": profile["profile_digest"]}  # fmt: skip
        self.assertTrue(matches_profile(profile, custody, design, audit))
        self.assertEqual(sum(f["cases"] for f in profile["qualification"].values()), 120)
        self.assertEqual(sum(f["cases"] for f in profile["reserve"].values()), 60)
        self.assertNotIn("invented-qualification", json.dumps(profile))
        labels["qualification"].reverse()
        self.assertEqual(build_profile(design, manifests, labels), (profile, audit))

    def test_rejects_relabelled_incomplete_or_duplicate_inventory(self) -> None:
        manifests, labels = invented()
        design = protocol(manifests)
        bad = copy.deepcopy(labels)
        bad["qualification"][1]["item_id"] = bad["qualification"][0]["item_id"]
        self.assertReason(R.QUALIFICATION_COVERAGE_INVALID, build_profile, design, manifests, bad)

        body = {key: value for key, value in design.items() if key != "protocol_digest"}
        body["datasets"]["reserve"]["artifact_digest"] = body["datasets"]["qualification"][
            "artifact_digest"
        ]
        self.assertReason(R.QUALIFICATION_CONTAMINATED, build_profile,
                          seal("protocol", body), manifests, labels)  # fmt: skip

        manifests["training"]["items"][0].pop("source_revisions")
        self.assertReason(R.QUALIFICATION_LEAK_CHECK_MISSING, build_profile,
                          protocol(manifests), manifests, labels)  # fmt: skip

    def test_shared_source_paths_block_even_with_different_bytes(self) -> None:
        manifests, labels = invented()
        exposed = manifests["development"]["items"][0]
        manifests["qualification"]["items"][0]["source_paths"] = exposed["source_paths"]
        self.assertReason(R.QUALIFICATION_CONTAMINATED, build_profile,
                          protocol(manifests), manifests, labels)  # fmt: skip
