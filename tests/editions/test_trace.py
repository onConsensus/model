"""Edition traces: status, evidence, approvals, publication and labels."""

from __future__ import annotations

import json
from typing import Any

import oc_testing
from editions import releases
from manifest import archive
from oc.core.canonical import digest_bytes
from oc.editions.decisions import SnapshotRegistry
from oc.editions.trace import edition_digest, trace_edition, utc
from oc.editions.workflows import read_jobs, workflow_map
from oc.manifest.records import DirectoryFiles

DRAFT = f"_drafts/{releases.STUDY}.md"
RELEASE_RECORDS = {"machine_replay", "methods_review", "editorial_approval", "release_asset"}


def codes(report: dict[str, Any], required: bool = True) -> set[str]:
    return {i["code"] for i in report["findings"] if i["code"] and i["required"] is required}


class EditionCase(oc_testing.Case):
    def trace(
        self,
        editions: releases.Editions,
        *,
        version: str = "1.0",
        as_of: str = releases.AS_OF,
        seen: dict[str, Any] | None = None,
        decisions: list[dict[str, Any]] | None = None,
        label: str | None = None,
        changes: dict[str, bytes | None] | None = None,
    ) -> dict[str, Any]:
        files = editions.files()
        for path, data in (changes or {}).items():
            if data is None:
                del files[path]
            else:
                files[path] = data
        root = self.tempdir()
        oc_testing.write_tree(root, files)
        document = {"schema_version": "1.0", "decisions": decisions or []}
        return trace_edition(
            DirectoryFiles(root),
            releases.STUDY,
            version,
            as_of=as_of,
            observations=seen,
            registry=SnapshotRegistry(document) if decisions is not None else None,
            label=label,
        )

    def released(self) -> tuple[releases.Editions, dict[str, Any]]:
        editions = releases.Editions(released=True)
        return editions, releases.observed(editions.files())


class StatusTest(EditionCase):
    def test_rehearsal(self) -> None:
        report = self.trace(releases.Editions(rehearsal=True))
        self.assertEqual((report["verdict"], report["state"]), ("PASS", "rehearsal"))
        self.assertIsNone(report["release"]["published_at"])
        missing = {r["name"] for r in report["receipts"] if r["state"] == "MISSING"}
        self.assertEqual(missing, RELEASE_RECORDS)
        self.assertEqual(report, self.trace(releases.Editions(rehearsal=True)))

    def test_candidate_and_reviewed(self) -> None:
        editions = releases.Editions()
        digest = edition_digest(editions.documents["1.0"]["edition"])
        self.assertEqual(self.trace(editions, decisions=[])["state"], "candidate")
        review = releases.decision(digest)
        report = self.trace(editions, decisions=[review])
        self.assertEqual((report["verdict"], report["state"]), ("PASS", "reviewed"))
        self.assertEqual(report["recorded_status"], "candidate")
        self.assertEqual([a["authorizes"] for a in report["approvals"]], [digest])
        for other in (
            releases.decision("sha256:" + "0" * 64),  # another version of the edition
            releases.decision(digest, "editorial_acceptance"),  # not a scientific review
            review | {"decided_at": "2026-04-01T00:00:00Z"},
            review | {"expires": releases.AS_OF},
        ):
            self.assertEqual(self.trace(editions, decisions=[other])["state"], "candidate")

    def test_a_review_does_not_lift_a_rehearsal(self) -> None:
        editions = releases.Editions(rehearsal=True)
        digest = edition_digest(editions.documents["1.0"]["edition"])
        report = self.trace(editions, decisions=[releases.decision(digest)])
        self.assertEqual(report["state"], "rehearsal")

    def test_released_as_of(self) -> None:
        editions, seen = self.released()
        report = self.trace(editions, seen=seen)
        self.assertEqual((report["verdict"], report["state"]), ("PASS", "released"))
        self.assertEqual({r["state"] for r in report["receipts"]}, {"PRESENT"})
        self.assertEqual(report["release"]["tag_commit"], releases.RELEASE_COMMIT)
        before = self.trace(editions, seen=seen, as_of="2026-01-31T00:00:00Z")
        self.assertEqual(before["state"], "candidate")
        self.assertIsNone(before["release"]["published_at"])
        self.assertEqual(
            (before["release"]["tag_commit"], before["approvals"][0]["applies"]), (None, True)
        )
        early = self.trace(editions, as_of="2026-01-10T10:01:00Z")
        self.assertEqual((early["state"], early["verdict"]), (None, "UNKNOWN"))
        self.assertIn("EDITIONS_NOT_YET", codes(early))

    def test_a_record_counts_from_its_own_moment(self) -> None:
        editions, seen = self.released()
        seen["tags"].append(seen["tags"][1] | {"name": "edition-2"})
        for item in (*seen["tags"], *seen["releases"], *seen["served"]):
            item["observed_at"] = releases.RELEASED
        seen["deployments"][0]["finished_at"] = releases.RELEASED
        report = self.trace(editions, seen=seen, as_of=releases.RELEASED, label="live")
        self.assertEqual((report["verdict"], report["state"]), ("PASS", "released"))
        self.assertEqual(report["release"]["published_at"], releases.RELEASED)
        self.assertEqual(report["release"]["unrelated_tags"], 2)
        editions.supersede("withdrawal", releases.RELEASED)
        self.assertEqual(self.trace(editions, as_of=releases.RELEASED)["state"], "withdrawn")
        report = self.trace(editions, as_of="2026-01-20T00:00:00Z")
        self.assertEqual([a["kind"] for a in report["approvals"]], ["methods_review"])
        report = self.trace(editions, as_of="2026-01-10T10:01:30Z")  # the run ended
        self.assertEqual(report["state"], "candidate")
        self.assertEqual(report["lineage"]["packages_with_same_result"], 1)
        candidate = releases.Editions()
        review = releases.decision(edition_digest(candidate.documents["1.0"]["edition"]))
        report = self.trace(candidate, decisions=[review], as_of=review["decided_at"])
        self.assertEqual(report["state"], "reviewed")
        self.assertEqual(
            [(a["applies"], a["accepts"]) for a in report["approvals"]], [(True, True)]
        )

    def test_release_section_before_publication(self) -> None:
        editions, seen = self.released()
        editions.documents["1.0"]["release"]["published_at"] = None
        editions.status["1.0"] = "candidate"
        report = self.trace(editions, seen=seen | {"tags": []})
        self.assertEqual((report["verdict"], report["state"]), ("PASS", "candidate"))

    def test_superseded_and_withdrawn(self) -> None:
        for kind, state in (("correction", "superseded"), ("withdrawal", "withdrawn")):
            editions, seen = self.released()
            editions.supersede(kind)
            report = self.trace(editions, seen=seen)
            self.assertEqual((report["verdict"], report["state"]), ("PASS", state))
            earlier = self.trace(editions, seen=seen, as_of="2026-02-09T00:00:00Z")
            self.assertEqual(earlier["state"], "released")
            self.assertEqual(self.trace(editions, version="1.1")["state"], "released")

    def test_successor_without_a_record(self) -> None:
        editions, seen = self.released()
        editions.supersede("correction")
        del editions.documents["1.1"]
        report = self.trace(editions, seen=seen)
        self.assertEqual(
            (report["state"], codes(report)), ("superseded", {"EDITIONS_SUCCESSOR_UNKNOWN"})
        )

    def test_released_rehearsal(self) -> None:
        editions = releases.Editions(rehearsal=True)
        document = editions.documents["1.0"]
        document["release"] = releases.release(edition_digest(document["edition"]))
        self.assertEqual(codes(self.trace(editions)), {"EDITIONS_REHEARSAL_RELEASED"})

    def test_unknown_edition(self) -> None:
        self.assertReason("EDITIONS_UNKNOWN", self.trace, releases.Editions(), version="2.0")
        path = f"{releases.FOLDER}/v1.0/edition.json"
        for data in (b'{"edition": {}, "release": null}', b'{"edition": [], "release": null}'):
            self.assertReason(
                "EDITIONS_RECORD_INVALID", self.trace, releases.Editions(), changes={path: data}
            )

    def test_times_are_compared_in_utc(self) -> None:
        self.assertEqual(utc("2026-01-05T01:00:00.5+01:00"), "2026-01-05T00:00:00Z")
        self.assertReason("EDITIONS_RECORD_INVALID", utc, "2026-01-05T01:00:00")
        self.assertReason("EDITIONS_RECORD_INVALID", utc, "yesterday")


class EvidenceTest(EditionCase):
    def test_edited_manifest(self) -> None:
        editions = releases.Editions()
        editions.documents["1.0"]["edition"]["class"] = "exploratory"
        report = self.trace(editions)
        self.assertEqual(codes(report), {"EDITIONS_DIGEST_MISMATCH", "EDITIONS_INDEX_MISMATCH"})

    def test_edition_in_the_wrong_folder(self) -> None:
        editions = releases.Editions()
        editions.documents["1.0"] = editions.document(releases.edition(editions.site, "1.7"))
        self.assertIn("EDITIONS_DIGEST_MISMATCH", codes(self.trace(editions)))

    def test_stale_prose(self) -> None:
        for path in (DRAFT, f"methodology/{releases.STUDY}/claims.json"):
            report = self.trace(releases.Editions(), changes={path: b"changed\n"})
            self.assertEqual((report["verdict"], codes(report)), ("FAIL", {"EDITIONS_STALE"}))
        report = self.trace(releases.Editions())
        self.assertIs(report["article"]["current"], True)
        self.assertNotIn("EDITIONS_REVISED_AFTER_RUN", codes(report, False))

    def test_published_article_has_moved(self) -> None:
        editions = releases.Editions()
        post = f"_posts/2026-02-01-{releases.STUDY}.md"
        text = editions.site.article
        elsewhere = f"_posts/old/{releases.STUDY}.md"
        report = self.trace(editions, changes={DRAFT: None, post: text, elsewhere: b"old"})
        self.assertIs(report["article"]["current"], True)
        other = post.replace("2026-02-01", "2026-02-02")
        report = self.trace(editions, changes={DRAFT: None, post: text, other: text})
        self.assertEqual(codes(report), {"EDITIONS_STALE"})

    def test_article_revised_after_the_run(self) -> None:
        editions = releases.Editions()
        revised = b"revised after the run\n"
        body = editions.documents["1.0"]["edition"]
        body["article"]["sha256"] = archive.sha(revised)
        editions.documents["1.0"] = editions.document(body)
        report = self.trace(editions, changes={DRAFT: revised})
        self.assertEqual(report["verdict"], "PASS")
        self.assertIn("EDITIONS_REVISED_AFTER_RUN", codes(report, False))

    def test_changed_protocol(self) -> None:
        path = f"methodology/{releases.STUDY}/protocol/v1.json"
        report = self.trace(releases.Editions(), changes={path: b"{}"})
        self.assertEqual(codes(report), {"EDITIONS_PROTOCOL_CHANGED"})
        # The run used another protocol than the edition registers.
        editions = releases.Editions()
        body = editions.documents["1.0"]["edition"]
        body["protocol"]["sha256"] = archive.sha(b"{}")
        editions.documents["1.0"] = editions.document(body)
        subjects = {f["subject"] for f in self.trace(editions, changes={path: b"{}"})["findings"]}
        self.assertIn("package", subjects)

    def test_changed_package(self) -> None:
        for name in (f"results/{releases.STUDY}.json", "manifest.json"):
            path = f"{archive.PACKAGE}/{name}"
            data = releases.Editions().files()[path] + b"\n"
            report = self.trace(releases.Editions(), changes={path: data})
            self.assertEqual(codes(report), {"EDITIONS_PACKAGE_MISMATCH"}, name)

    def test_edition_that_names_other_evidence(self) -> None:
        def change(member: str, **values: Any) -> set[str]:
            editions = releases.Editions()
            body = editions.documents["1.0"]["edition"]
            target = body["analysis"]["result"] if member == "result" else body[member]
            target.update(values)
            editions.documents["1.0"] = editions.document(body)
            return codes(self.trace(editions))

        package = {"EDITIONS_PACKAGE_MISMATCH"}
        self.assertEqual(change("result", sha256="0" * 64), package)
        self.assertEqual(change("result", path="results/other.json"), package)
        self.assertEqual(change("source", commit="0" * 40), package)
        self.assertEqual(change("source", package_manifest_sha256="0" * 64), package)
        script = [{"path": "scripts/other.py", "sha256": "0" * 64}]
        self.assertEqual(change("analysis", scripts=script), package)
        self.assertEqual(change("protocol", sha256="0" * 64), {"EDITIONS_PROTOCOL_CHANGED"})

    def test_index(self) -> None:
        editions = releases.Editions()
        editions.status["1.0"] = "released"
        report = self.trace(editions)
        self.assertEqual((report["verdict"], codes(report)), ("FAIL", {"EDITIONS_INDEX_MISMATCH"}))
        for data in (None, b"{}"):
            report = self.trace(releases.Editions(), changes={"_data/research_editions.json": data})
            self.assertEqual((report["verdict"], report["recorded_status"]), ("UNKNOWN", None))

    def test_newer_package_with_the_same_result(self) -> None:
        editions = releases.Editions()
        later = archive.Site()
        later.source, later.run_id = "c" * 40, "9000000005"
        later.receipt_changes = {"completed_at": "2026-02-05T00:00:00Z"}
        editions.extra = later.package_files()
        report = self.trace(editions)
        lineage = report["lineage"]
        self.assertEqual(lineage["edition"]["package"], archive.PACKAGE)
        self.assertEqual(lineage["newest"]["package"], later.package)
        self.assertEqual((lineage["same_package"], lineage["same_result"]), (False, True))
        self.assertEqual(lineage["packages_with_same_result"], 2)
        self.assertIn("EDITIONS_NEWER_EVIDENCE", codes(report, False))
        earlier = self.trace(editions, as_of="2026-02-01T00:00:00Z")["lineage"]
        self.assertEqual((earlier["same_package"], earlier["packages_with_same_result"]), (True, 1))
        # A package without a time is counted, but cannot be called newest.
        later.receipt_changes = {"completed_at": None}
        editions.extra = later.package_files()
        later.source, later.run_id = "d" * 40, "9000000006"
        editions.extra |= later.package_files()
        report = self.trace(editions)
        self.assertEqual(report["lineage"]["undated_with_same_result"], 2)
        self.assertIs(report["lineage"]["same_package"], True)
        subjects = {f["subject"] for f in report["findings"] if f["check"] == "lineage"}
        self.assertEqual(subjects, {"2 packages"})
        self.assertIn("EDITIONS_PACKAGE_UNDATED", codes(report, False))


class ApprovalTest(EditionCase):
    def section(self, member: str, **changes: Any) -> dict[str, Any]:
        editions, seen = self.released()
        section = editions.documents["1.0"]["release"]
        if member == "tag":
            section |= changes
        elif changes:
            section[member] |= changes
        else:
            section[member] = None
        return self.trace(editions, seen=seen)

    def test_approval_of_another_digest(self) -> None:
        for kind in ("methods_review", "editorial_approval"):
            report = self.section(kind, edition_digest="0" * 64)
            self.assertEqual(
                codes(report), {"EDITIONS_APPROVAL_OTHER_DIGEST", "EDITIONS_APPROVAL_REJECTED"}
            )
            approval = next(a for a in report["approvals"] if a["kind"] == kind)
            self.assertIs(approval["applies"], False)
            rejected = [r["name"] for r in report["receipts"] if r["state"] == "REJECTED"]
            self.assertEqual(rejected, [kind])

    def test_rejection(self) -> None:
        for kind in ("methods_review", "editorial_approval"):
            report = self.section(kind, decision="reject")
            self.assertEqual(codes(report), {"EDITIONS_APPROVAL_REJECTED"})
        report = self.section("machine_replay", matched=False)
        self.assertEqual(codes(report), {"EDITIONS_APPROVAL_REJECTED"})
        limits = self.section("methods_review", decision="accept_with_limits")
        self.assertEqual(limits["verdict"], "PASS")

    def test_missing_release_record(self) -> None:
        for kind in ("machine_replay", "methods_review", "editorial_approval", "asset"):
            report = self.section(kind)
            self.assertEqual(
                (report["verdict"], codes(report)), ("UNKNOWN", {"EDITIONS_RECEIPT_MISSING"})
            )

    def test_missing_run_record(self) -> None:
        path = f"{releases.FOLDER}/v1.0/provenance/runs/{archive.RUN_ID}.json"
        report = self.trace(releases.Editions(), changes={path: None})
        self.assertEqual((report["verdict"], codes(report)), ("FAIL", {"EDITIONS_RECEIPT_MISSING"}))

    def test_owner_deciding_alone_is_disclosed(self) -> None:
        for kind, changes in (
            ("methods_review", {"independent": False}),
            ("editorial_approval", {"approver": "synthetic-author"}),
        ):
            report = self.section(kind, **changes)
            self.assertEqual(report["verdict"], "PASS")
            self.assertIn("EDITIONS_APPROVAL_NOT_INDEPENDENT", codes(report, False))
            own = {a["kind"]: a["independent"] for a in report["approvals"]}
            code = "EDITIONS_APPROVAL_NOT_INDEPENDENT"
            subjects = [f["subject"] for f in report["findings"] if f["code"] == code]
            self.assertEqual(subjects, [kind])
            self.assertEqual(
                own, {"methods_review": True, "editorial_approval": True} | {kind: False}
            )
        self.assertNotIn("synthetic-author", str(report), "a trace names no person")

    def test_tags(self) -> None:
        report = self.section("tag", tag="edition-3")
        self.assertEqual(codes(report), {"EDITIONS_TAG_UNRELATED"})
        editions, seen = self.released()
        for change in (
            {"tags": seen["tags"][1:]},  # only the publication issue has a tag
            {"releases": []},
            {"releases": [seen["releases"][0] | {"draft": True}]},
        ):
            report = self.trace(editions, seen=seen | change)
            self.assertEqual(
                (report["verdict"], codes(report)), ("UNKNOWN", {"EDITIONS_TAG_UNOBSERVED"})
            )
        # A tag on a candidate has no release record behind it.
        report = self.trace(releases.Editions(), seen=seen)
        self.assertEqual(codes(report), {"EDITIONS_TAG_UNRELATED"})

    def test_publication_issues_are_another_namespace(self) -> None:
        report = self.trace(
            releases.Editions(), seen=releases.observed(releases.Editions().files()) | {"tags": []}
        )
        self.assertEqual(
            report["publication_issues"], [{"number": 3, "tag": "edition-3", "commit": "9" * 40}]
        )
        self.assertEqual(report["release"]["expected_tag"], releases.TAG)
        editions = releases.Editions()
        report = self.trace(editions, changes={"_data/publication_editions.json": None})
        self.assertEqual((report["publication_issues"], report["verdict"]), ([], "PASS"))


class PublicationTest(EditionCase):
    def publication(self, *deployments: dict[str, Any]) -> tuple[str, str | None, bool]:
        editions, seen = self.released()
        found = self.trace(editions, seen=seen | {"deployments": list(deployments)})["publication"]
        return found["state"], found["run_id"], found["later_run_failed"]

    def test_deployments(self) -> None:
        good = releases.deployment("1", "2026-02-01T01:00:00Z")
        later = "2026-02-02T01:00:00Z"
        self.assertEqual(self.publication(), ("not_observed", None, False))
        self.assertEqual(self.publication(good), ("verified", "1", False))
        self.assertEqual(
            self.publication(good, releases.deployment("2", later, postverify="failure")),
            ("failed_postverify", "2", False),
        )
        self.assertEqual(
            self.publication(good, releases.deployment("2", later, postverify="skipped")),
            ("unverified", "2", False),
        )
        # A run that never published leaves the earlier site in place.
        self.assertEqual(
            self.publication(releases.deployment("2", later, "failure", "skipped"), good),
            ("verified", "1", True),
        )
        rollback = releases.deployment("3", later) | {"kind": "rollback"}
        self.assertEqual(self.publication(good, rollback), ("rolled_back", "3", False))
        future = releases.deployment("4", "2026-04-01T00:00:00Z")
        self.assertEqual(self.publication(good, future), ("verified", "1", False))

    def test_live(self) -> None:
        editions, seen = self.released()
        report = self.trace(editions, seen=seen, label="live")
        self.assertEqual((report["verdict"], report["label"]["holds"]), ("PASS", True))
        failed = [releases.deployment("1", "2026-02-01T01:00:00Z", postverify="failure")]
        wrong = [seen["served"][0] | {"digest": digest_bytes(b"other")}]
        for change in (
            {"deployments": failed},
            {"deployments": []},
            {"served": []},
            {"served": wrong},
        ):
            report = self.trace(editions, seen=seen | change, label="live")
            self.assertEqual(codes(report), {"EDITIONS_LABEL_UNSUPPORTED"})
        self.assertIn("EDITIONS_SERVED_MISMATCH", codes(report, False))

    def test_latest_view_of_a_served_file(self) -> None:
        editions, seen = self.released()
        old = seen["served"][0] | {"digest": digest_bytes(b"old"), "observed_at": releases.RELEASED}
        future = old | {"observed_at": "2026-04-01T00:00:00Z"}
        report = self.trace(editions, seen=seen | {"served": [future, *seen["served"], old]})
        self.assertIs(report["publication"]["served_matches"], True)

    def test_labels(self) -> None:
        candidate = releases.Editions()
        seen = releases.observed(candidate.files()) | {"tags": []}
        for label in ("live", "released", "reviewed", "rehearsal", "superseded", "withdrawn"):
            report = self.trace(candidate, seen=seen, label=label)
            self.assertEqual(codes(report), {"EDITIONS_LABEL_UNSUPPORTED"}, label)
        self.assertIs(self.trace(candidate, label="candidate")["label"]["holds"], True)
        # The name of the status is right, but the edition no longer matches its article.
        report = self.trace(candidate, label="candidate", changes={DRAFT: b"changed\n"})
        self.assertIs(report["label"]["holds"], False)


class WorkflowTest(oc_testing.Case):
    def map(self, name: str = "", old: str = "", new: str = "") -> dict[str, Any]:
        files = releases.Editions().files()
        if name:
            path = f".github/workflows/{name}.yml"
            files[path] = files[path].replace(old.encode(), new.encode())
        root = self.tempdir()
        oc_testing.write_tree(root, files)
        return workflow_map(DirectoryFiles(root))

    def test_map(self) -> None:
        report = self.map()
        self.assertEqual((report["verdict"], report["invokes"]), ("PASS", False))
        self.assertEqual(len({w["namespace"] for w in report["workflows"]}), 3)
        gates = [j["name"] for w in report["workflows"] for j in w["jobs"] if j["human_gate"]]
        self.assertEqual(gates, ["promote"])

    def test_changed_workflow(self) -> None:
        for change in (
            ("deploy", "needs: [build, verify]", "needs: [build]"),
            ("deploy", "  verify:\n", "  check:\n"),
            ("publication-editions", "  validate:\n", "  extra:\n    x: 1\n  validate:\n"),
        ):
            report = self.map(*change)
            self.assertEqual(codes(report), {"EDITIONS_WORKFLOW_CHANGED"})

    def test_missing_workflow(self) -> None:
        report = workflow_map(DirectoryFiles(self.tempdir()))
        self.assertEqual(
            (report["verdict"], codes(report)), ("UNKNOWN", {"EDITIONS_WORKFLOW_MISSING"})
        )
        self.assertFalse(any(j["present"] for w in report["workflows"] for j in w["jobs"]))

    def test_reader(self) -> None:
        jobs = read_jobs(releases.WORKFLOWS["research-release"])
        self.assertEqual(jobs["promote"], ("unit_tests", "assemble", "replay"))
        self.assertEqual((jobs["assemble"], jobs["replay"]), ((), ("assemble",)))
        self.assertEqual(read_jobs("on: push\n"), {})
        self.assertNotIn("permissions", read_jobs(releases.WORKFLOWS["deploy"]))


class CommandTest(oc_testing.Case):
    ROOT = str(releases.FIXTURE / "root")

    def test_fixture_matches_its_generator(self) -> None:
        self.assertEqual(oc_testing.read_tree(releases.FIXTURE), releases.fixture())

    def test_commands(self) -> None:
        command = ("edition", "trace", self.ROOT, releases.STUDY, "--version", "1.0")
        command += ("--as-of", releases.AS_OF)
        seen = ("--observations", str(releases.FIXTURE / "observations.json"))
        before = oc_testing.read_tree(releases.FIXTURE)
        code, report = oc_testing.run_cli(*command, *seen, "--label", "rehearsal")
        self.assertEqual((code, report["state"]), (0, "rehearsal"))
        self.assertEqual(oc_testing.run_cli(*command, *seen, "--label", "rehearsal")[1], report)
        self.assertEqual(oc_testing.run_cli(*command, *seen, "--label", "live")[0], 3)
        path = self.tempdir() / "decisions.json"
        decisions = [releases.decision(report["edition_digest"])]
        path.write_text(json.dumps({"schema_version": "1.0", "decisions": decisions}))
        code, report = oc_testing.run_cli(*command, "--decisions", str(path))
        self.assertEqual((code, len(report["approvals"])), (0, 1))
        self.assertEqual(oc_testing.run_cli("edition", "workflows", self.ROOT)[0], 0)
        self.assertEqual(oc_testing.read_tree(releases.FIXTURE), before, "nothing was written")

    def test_as_of_must_be_a_time(self) -> None:
        files = DirectoryFiles(releases.FIXTURE / "root")
        self.assertReason(
            "INVALID_TIMESTAMP", trace_edition, files, releases.STUDY, "1.0", as_of="today"
        )
