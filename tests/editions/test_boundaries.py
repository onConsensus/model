"""Publication and provenance regressions over invented edition records."""

from __future__ import annotations

from editions import releases
from editions.test_trace import EditionCase, codes
from manifest import archive
from oc.core.canonical import digest_bytes
from oc.editions.trace import utc


class ReleaseBoundaries(EditionCase):
    def test_released_successor_without_backlink_does_not_leave_old_edition_live(self) -> None:
        editions, seen = self.released()
        for kind, expected in (
            ("withdrawal", "withdrawn"),
            ("correction", "superseded"),
            ("amendment", "superseded"),
        ):
            editions.supersede(kind)
            editions.documents["1.0"]["release"]["superseded_by"] = None
            editions.status["1.0"] = "released"
            report = self.trace(editions, seen=seen, label="live")
            self.assertEqual((report["verdict"], report["state"]), ("FAIL", expected))
            self.assertIn("EDITIONS_SUCCESSOR_CONFLICT", codes(report))
            self.assertFalse(report["label"]["holds"])
            earlier = self.trace(editions, seen=seen, as_of="2026-02-05T00:00:00Z")
            self.assertEqual(earlier["state"], "released")

    def test_observation_freshness_is_required_at_both_publication_steps(self) -> None:
        editions, seen = self.released()
        early = "2026-01-15T00:00:00Z"
        for key, field, value in (
            ("deployments", "finished_at", early),
            ("served", "observed_at", early),
            ("served", "observed_at", releases.RELEASED),
            ("served", "commit", "c" * 40),
        ):
            changed = seen | {key: [seen[key][0] | {field: value}]}
            report = self.trace(editions, seen=changed, label="live")
            self.assertIn("EDITIONS_LABEL_UNSUPPORTED", codes(report))
            self.assertIn("EDITIONS_PUBLICATION_SEQUENCE_UNPROVEN", codes(report, False))

    def test_release_asset_and_date_must_match_the_record(self) -> None:
        editions, seen = self.released()
        for extra in (
            {"asset_digests": [digest_bytes(b"different asset")]},
            {"published_at": "2026-01-01T00:00:00Z"},
        ):
            observed = seen | {"releases": [seen["releases"][0] | extra]}
            report = self.trace(editions, seen=observed, label="live")
            self.assertIn("EDITIONS_RELEASE_OBSERVATION_MISMATCH", codes(report))
            self.assertFalse(report["label"]["holds"])

    def test_latest_observations_win_in_any_listing_order(self) -> None:
        editions, seen = self.released()
        old = seen["tags"][0]
        tag = old | {"commit": "b" * 40, "observed_at": "2026-02-03T00:00:00Z"}
        public = seen["releases"][0]
        draft = public | {"draft": True, "observed_at": "2026-02-03T00:00:00Z"}
        for tags, releases_observed in (
            ([tag, old], [draft, public]),
            ([old, tag], [public, draft]),
        ):
            report = self.trace(editions, seen=seen | {"tags": tags, "releases": releases_observed})
            self.assertEqual(report["release"]["tag_commit"], tag["commit"])
            self.assertEqual(report["verdict"], "UNKNOWN")
            self.assertIn("EDITIONS_TAG_UNOBSERVED", codes(report))

    def test_conflicting_latest_tags_fail_closed(self) -> None:
        editions, seen = self.released()
        conflict = seen["tags"][0] | {"commit": "b" * 40}
        for tags in ([conflict, *seen["tags"]], [*seen["tags"], conflict]):
            report = self.trace(editions, seen=seen | {"tags": tags})
            self.assertIn("EDITIONS_OBSERVATION_AMBIGUOUS", codes(report))
            self.assertIsNone(report["release"]["tag_commit"])

    def test_published_post_does_not_hide_behind_current_draft(self) -> None:
        editions, seen = self.released()
        path = f"_posts/2026-02-01-{releases.STUDY}.md"
        report = self.trace(editions, seen=seen, changes={path: b"rewritten synthetic article"})
        self.assertIn("EDITIONS_STALE", codes(report))
        self.assertFalse(report["article"]["current"])

    def test_provenance_record_must_match_the_selected_run(self) -> None:
        editions, seen = self.released()
        path = f"{releases.FOLDER}/v1.0/provenance/runs/{archive.RUN_ID}.json"
        wrong = archive.run_record(archive.attempt() | {"head_sha": "f" * 40})
        report = self.trace(editions, seen=seen, changes={path: wrong})
        self.assertIn("EDITIONS_RUN_MISMATCH", codes(report))
        self.assertIn({"name": f"run {archive.RUN_ID}", "state": "REJECTED"}, report["receipts"])

    def test_unrepresentable_utc_is_refused(self) -> None:
        self.assertReason("EDITIONS_RECORD_INVALID", utc, "0001-01-01T00:00:00+14:00")
        self.assertEqual(utc("0001-01-01T00:00:00Z"), "0001-01-01T00:00:00Z")
