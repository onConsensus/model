import copy
import json
import unittest
from fractions import Fraction
from typing import Any

from evaluation import bundles
from evaluation.cases import CASES
from oc.evaluation.lineage import contamination, partition, suite_lineage
from oc.evaluation.mock import responder
from oc.evaluation.reasons import EvaluationReason as R
from oc.evaluation.stats import mcnemar_ppm, percentile, rate
from oc.evaluation.suite import Grant, KeyStore, Role, Suite
from oc_testing import ROOT, Case, write_tree

BUILDERS = ("implementer-one", "implementer-two")


class HiddenAnswers(Case):
    """A synthetic stand-in for a private suite. No private case exists here."""

    def setUp(self) -> None:
        self.files = bundles.build(CASES[:2], split="qualification")
        self.root = self.tempdir()
        write_tree(self.root, self.files)
        self.suite = Suite.load(self.root)
        self.restrict(self.root)

    def restrict(self, root: Any) -> None:
        (root / "keys").chmod(0o700)
        for path in (root / "keys").iterdir():
            path.chmod(0o600)

    def grant(self, **changes: Any) -> Grant:
        members = {"identity_ref": "evaluator-one", "role": Role.EVALUATOR}
        return Grant(**(members | {"suite_digest": self.suite.digest} | changes))

    def open(self, grant: Grant | None, implementers: Any = BUILDERS) -> KeyStore:
        return KeyStore(self.root / "keys", self.suite, grant, implementers=implementers)

    def test_an_independent_evaluator_opens_the_keys(self) -> None:
        for role in (Role.EVALUATOR, Role.CUSTODIAN):
            key = self.open(self.grant(role=role)).get(CASES[0].id)
            self.assertEqual(key["case_id"], CASES[0].id)

    def test_everyone_else_is_refused(self) -> None:
        for grant, implementers in (
            (None, BUILDERS),
            (self.grant(role=Role.IMPLEMENTER), BUILDERS),
            (self.grant(role="implementer"), BUILDERS),
            (self.grant(role="somebody"), BUILDERS),
            (self.grant(identity_ref=BUILDERS[0]), BUILDERS),
            (self.grant(suite_digest="sha256:" + "0" * 64), BUILDERS),
            (self.grant(), ()),
        ):
            self.assertReason(R.EVALUATION_KEY_ACCESS_DENIED, self.open, grant, implementers)

    def test_exposed_keys_are_refused(self) -> None:
        path = self.root / "keys" / f"{CASES[0].id}.json"
        path.chmod(0o640)
        self.assertReason(R.EVALUATION_KEY_EXPOSED, self.open, self.grant())
        self.restrict(self.root)
        path.unlink()
        path.symlink_to(self.root / "suite.json")
        self.assertReason(R.EVALUATION_KEY_EXPOSED, self.open, self.grant())
        path.unlink()
        (self.root / ".git").mkdir()
        self.assertReason(R.EVALUATION_KEY_EXPOSED, self.open, self.grant())

    def test_puppets_refuse_private_keys(self) -> None:
        keys = self.open(self.grant())
        self.assertReason(R.EVALUATION_KEY_ACCESS_DENIED, responder, "reference", self.suite, keys)

    def test_no_private_split_is_committed(self) -> None:
        for path in ROOT.glob("tests/fixtures/**/suite.json"):
            self.assertEqual(json.loads(path.read_text())["split"], "development", path)


def item(name: str, split: str, **changes: Any) -> dict[str, Any]:
    number = sum(name.encode()) * 7919
    return {
        "item_id": name, "split": split, "study": f"study-{name}",
        "source_family": f"family-{name}", "template_family": f"template-{name}", "parent": None,
        "created_at": "2026-03-01T00:00:00Z" if split != "development" else "2026-01-01T00:00:00Z",
        "source_digests": [f"sha256:{number:064x}"], "content_digest": f"sha256:{number + 1:064x}",
        "shingles": [f"{number + i:016x}" for i in range(4)],
    } | changes  # fmt: skip


def lineage(*items: dict[str, Any]) -> dict[str, Any]:
    return {"schema_version": "1.0", "items": list(items)}


class Contamination(Case):
    def test_unrelated_splits_are_clean(self) -> None:
        found = contamination(
            [lineage(item("a", "development")), lineage(item("q", "qualification"))]
        )
        self.assertEqual((found["outcome"], found["findings"]), ("CLEAN", []))
        self.assertEqual(found["splits"], {"development": 1, "qualification": 1})

    def test_every_deliberate_leak_is_found(self) -> None:
        public = item("a", "development")
        leaks = {
            R.EVALUATION_SHARED_STUDY: {"study": public["study"]},
            R.EVALUATION_SHARED_SOURCE_FAMILY: {"source_family": public["source_family"]},
            R.EVALUATION_SHARED_TEMPLATE: {"template_family": public["template_family"]},
            R.EVALUATION_SHARED_SOURCE: {"source_digests": public["source_digests"]},
            R.EVALUATION_DUPLICATE_PROMPT: {"content_digest": public["content_digest"]},
            R.EVALUATION_NEAR_DUPLICATE: {"shingles": [*public["shingles"][:3], "f" * 16]},
            R.EVALUATION_SHARED_ANCESTOR: {"parent": "a"},
            R.EVALUATION_TIME_OVERLAP: {"created_at": public["created_at"]},
        }
        for split in ("qualification", "reserve"):
            for code, change in leaks.items():
                with self.subTest(code=code, split=split):
                    found = contamination([lineage(public, item("secret-q", split, **change))])
                    self.assertEqual(found["outcome"], "CONTAMINATED")
                    self.assertEqual([f["code"] for f in found["findings"]], [code])
                    # The report may leave the custodian, so it names no private case.
                    self.assertNotIn("secret-q", json.dumps(found))

    def test_a_held_out_text_inside_a_long_document_is_found(self) -> None:
        held = item("q", "qualification")
        longer = [*held["shingles"], *(f"{i:016x}" for i in range(1, 90))]
        document = item(
            "a", "training", shingles=longer, created_at="2026-01-01T00:00:00Z"
        )  # fmt: skip
        for pair in ((held, document), (document, held)):
            found = contamination([lineage(*pair)])
            self.assertEqual([f["code"] for f in found["findings"]], [R.EVALUATION_NEAR_DUPLICATE])
        # A short public phrase inside a held-out text is not a leak of that text.
        phrase = document | {"shingles": held["shingles"][:1]}
        self.assertEqual(contamination([lineage(held, phrase)])["outcome"], "CLEAN")

    def test_relation_through_an_unlisted_parent(self) -> None:
        found = contamination(
            [lineage(item("a", "retrieval", created_at="2026-01-01T00:00:00Z", parent="lost"),
                     item("q", "qualification", parent="lost"))]
        )  # fmt: skip
        self.assertEqual([f["code"] for f in found["findings"]], [R.EVALUATION_SHARED_ANCESTOR])

    def test_repeats_inside_a_split(self) -> None:
        first = item("a", "development")
        twin = item("b", "development", content_digest=first["content_digest"])
        found = contamination([lineage(first, twin)])
        self.assertEqual(found["findings"][0]["public_item_ids"], ["a", "b"])
        self.assertReason(
            R.EVALUATION_LINEAGE_INVALID, contamination, [lineage(first), lineage(first)]
        )

    def test_the_public_suite_has_no_repeats(self) -> None:
        document = suite_lineage(Suite.load(bundles.ROOT))
        self.assertEqual(contamination([document])["findings"], [])

    def test_a_renumbered_copy_of_a_public_case_is_found(self) -> None:
        """The realistic leak: same template, other numbers, every label changed."""
        document = suite_lineage(Suite.load(bundles.ROOT))
        root = self.tempdir()
        copied = copy.deepcopy(CASES[0])
        copied.id = "private-one"
        copied.prompt = copied.prompt.replace("synthetic", "invented")
        kind, text = copied.sources["result"]
        copied.sources["result"] = (kind, text.replace("240", "312").replace("187", "95"))
        later = lambda c: c["lineage"].update(created_at="2026-01-12T00:00:00Z")  # noqa: E731
        write_tree(root, bundles.build([copied], split="qualification", edit_case=later))
        suite = Suite.load(root)
        found = contamination([document, suite_lineage(suite)])
        self.assertIn(R.EVALUATION_NEAR_DUPLICATE, [f["code"] for f in found["findings"]])

    def test_partition_keeps_related_items_together(self) -> None:
        items = [item(f"i{n}", "development") for n in range(60)]
        for index in range(0, 60, 3):
            items[index + 1]["study"] = items[index]["study"]
            items[index + 2]["parent"] = items[index + 1]["item_id"]
        shares = {"development": 500_000, "qualification": 300_000, "reserve": 200_000}
        assigned = partition(lineage(*items), shares, "seed-1")
        self.assertEqual(assigned, partition(lineage(*reversed(items)), shares, "seed-1"))
        self.assertEqual(set(assigned.values()), set(shares))
        for index in range(0, 60, 3):
            self.assertEqual(len({assigned[f"i{index + n}"] for n in range(3)}), 1)
        self.assertReason(
            R.EVALUATION_LINEAGE_INVALID, partition, lineage(*items), {"development": 1}, "s"
        )


class Statistics(Case):
    def test_wilson_interval(self) -> None:
        # Published values: 8 of 10 gives 0.490 to 0.943, 16 of 20 gives 0.584 to 0.919.
        for k, n, low, high in ((8, 10, 490, 943), (16, 20, 584, 919), (0, 20, 0, 161)):
            found = rate(k, n)
            self.assertEqual(
                (round(found["low_ppm"], -3) // 1000, round(found["high_ppm"], -3) // 1000),
                (low, high),
            )
        self.assertEqual(rate(20, 20)["high_ppm"], 1_000_000)

    def test_empty_denominator_has_no_rate(self) -> None:
        self.assertEqual(
            rate(0, 0),
            {"numerator": 0, "denominator": 0, "rate_ppm": None, "low_ppm": None, "high_ppm": None},
        )
        self.assertRaises(ValueError, rate, 2, 1)

    def test_mcnemar(self) -> None:
        self.assertEqual(mcnemar_ppm(0, 0), 1_000_000)
        self.assertEqual(mcnemar_ppm(5, 0), int(Fraction(2, 32) * 1_000_000))
        self.assertEqual(mcnemar_ppm(3, 3), 1_000_000)

    def test_p95_needs_twenty_values(self) -> None:
        self.assertIsNone(percentile(range(19), 95))
        self.assertEqual(percentile(range(20), 95), 18)
        self.assertEqual(percentile([5], 50), 5)


if __name__ == "__main__":
    unittest.main()
