"""Git-bound publication checks over synthetic histories."""

from __future__ import annotations

from editions import releases
from editions.test_trace import EditionCase, codes
from index.repository import Repository
from oc.editions.trace import trace_edition
from oc.manifest.records import GitFiles
from oc_testing import run_cli


class PinnedPublication(EditionCase):
    def test_release_and_served_bytes_are_checked_at_the_observed_revisions(self) -> None:
        editions, seen = self.released()
        files = {path: data.decode() for path, data in editions.files().items()}
        repo = Repository(self, files)
        original = repo.head
        path = f"{releases.FOLDER}/v1.0/edition.json"

        def report(tag: str, deploy: str, as_of: str = releases.AS_OF):
            observed = seen | {
                "tags": [seen["tags"][0] | {"commit": tag}],
                "deployments": [seen["deployments"][0] | {"commit": deploy}],
                "served": [seen["served"][0] | {"commit": deploy}],
            }
            return trace_edition(
                GitFiles(repo.root, repo.head),
                releases.STUDY,
                "1.0",
                as_of=as_of,
                observations=observed,
                label="live",
                include_provenance=True,
            )

        correct = report(original, original)
        self.assertTrue(correct["label"]["holds"])
        self.assertEqual(correct, report(original, original))
        self.assertEqual(correct["provenance"]["snapshot_revision"], f"git:{original}")
        self.assertTrue(correct["provenance"]["exact_snapshot"])
        edges = {edge["relation"]: edge for edge in correct["provenance"]["edges"]}
        self.assertEqual(edges["served_revision"]["to"], f"git:{original}")
        self.assertEqual(edges["release_tag"]["outcome"], "PASS")
        self.assertIn("selects_package", edges)

        editions.supersede("withdrawal")
        superseded = {name: data.decode() for name, data in editions.files().items()}
        repo.commit(superseded)
        historical = report(original, original, "2026-02-05T00:00:00Z")
        self.assertTrue(historical["label"]["holds"])
        after = report(original, original)
        self.assertEqual(after["state"], "withdrawn")
        self.assertFalse(after["label"]["holds"])

        bad = editions.documents["1.0"]["edition"] | {"article": {"slug": "unrelated"}}
        repo.commit({path: releases.archive.pretty({"edition": bad, "release": None}).decode()})
        bad_commit = repo.head
        repo.commit({path: superseded[path]})
        wrong_tag = report(bad_commit, original, "2026-02-05T00:00:00Z")
        self.assertIn("EDITIONS_RELEASE_OBSERVATION_MISMATCH", codes(wrong_tag))
        wrong_deploy = report(original, bad_commit, "2026-02-05T00:00:00Z")
        self.assertIn("EDITIONS_SERVED_MISMATCH", codes(wrong_deploy, False))
        self.assertFalse(wrong_deploy["label"]["holds"])
        missing = report("f" * 40, original, "2026-02-05T00:00:00Z")
        self.assertIn("EDITIONS_REVISION_UNAVAILABLE", codes(missing))
        self.assertFalse(missing["label"]["holds"])

    def test_cli_prints_opt_in_provenance(self) -> None:
        editions = releases.Editions(rehearsal=True)
        repo = Repository(self, {path: data.decode() for path, data in editions.files().items()})
        code, result = run_cli(
            "edition-trace",
            str(repo.root),
            releases.STUDY,
            "--version",
            "1.0",
            "--revision",
            repo.head,
            "--as-of",
            releases.AS_OF,
            "--provenance",
            "--label",
            "rehearsal",
        )
        self.assertEqual((code, result["state"]), (0, "rehearsal"))
        self.assertTrue(result["provenance"]["exact_snapshot"])
