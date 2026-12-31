import unittest
from typing import Any

from editorial.desk import (
    ABOUT,
    AS_OF,
    DESK,
    DRAFT,
    FOLDER,
    decision,
    dossier,
    files,
    person,
    piece,
    proposed,
    receipt,
    record,
    seen,
)
from factcheck.study import ARTICLE
from index.repository import Repository
from oc.core.canonical import digest_bytes
from oc.editorial.report import render, review
from oc.editorial.survey import survey
from oc.index.site import SiteIndex
from oc_testing import Case, read_tree, run_cli

Report = dict[str, Any]


class Base(Case):
    desk: SiteIndex

    @classmethod
    def setUpClass(cls) -> None:
        holder = Case()
        cls.addClassCleanup(holder.doCleanups)
        cls.desk = Repository(holder, DESK).index()

    def index(self, **extra: str) -> SiteIndex:
        return Repository(self, DESK | extra).index() if extra else self.desk

    def review(self, document: Any = None, draft: str = DRAFT, *, index: SiteIndex | None = None,
               found: Any = None, as_of: str = AS_OF, **changes: Any) -> Report:  # fmt: skip
        document = (document or piece(draft)) | changes
        return review(draft.encode(), "draft.md", document, index or self.index(), as_of,
                      found or dossier(draft))  # fmt: skip

    def problems(self, report: Report) -> dict[str, str]:
        return {p["code"].removeprefix("EDITORIAL_"): p["outcome"] for p in report["problems"]}

    def stage(self, report: Report, name: str) -> tuple[str, list[str]]:
        found = next(s for s in report["stages"] if s["stage"] == name)
        return found["state"], [c.removeprefix("EDITORIAL_") for c in found["codes"]]


class Stages(Base):
    def test_a_complete_history(self) -> None:
        report = self.review()
        self.assertEqual(report["problems"], [])
        self.assertEqual({s["state"] for s in report["stages"]}, {"done"})
        self.assertEqual(report["label"], "published")
        self.assertEqual(set(report["readiness"].values()), {True})
        self.assertEqual(report["people"], {"authors": ["ada"], "editors": ["ben"]})

    def test_green_checks_complete_no_review(self) -> None:
        report = self.review(proposed())
        self.assertEqual(self.stage(report, "checks"), ("done", []))
        for name in ("technical_review", "fact_check", "editorial_review", "author_decision"):
            self.assertEqual(self.stage(report, name), ("open", ["EVIDENCE_MISSING"]))
        self.assertEqual(report["label"], "proposed")
        self.assertEqual(report["readiness"], {"draft_ready": True, "reviewed": False,
                                               "approved": False, "published": False})  # fmt: skip

    def test_every_change_of_the_draft_reopens_it(self) -> None:
        report = self.review(piece(), DRAFT + "\nOne more sentence.\n")
        states = {s["stage"]: s["state"] for s in report["stages"]}
        self.assertEqual({k for k, v in states.items() if v == "done"},
                         {"brief", "dossier", "outline"})  # fmt: skip
        self.assertEqual({v for k, v in states.items() if k not in ("brief", "dossier", "outline")},
                         {"outdated"})  # fmt: skip
        self.assertEqual(report["label"], "proposed")

    def test_who_may_complete_a_stage(self) -> None:
        now = digest_bytes(DRAFT.encode())
        science = decision("scientific_review", "scientific_reviewer", "cy", now)

        def editorial(**changes: Any) -> dict[str, Any]:
            kind = changes.pop("kind", "editorial_acceptance")
            role, who = changes.pop("role", "editor"), changes.pop("who", "ben")
            found = decision(kind, role, who, now, **changes)
            return {"decisions": [science, found]}

        def facts(who: str, **changes: Any) -> dict[str, Any]:
            kept = [r for r in piece()["records"] if r["stage"] != "fact_check"]
            return {"records": [*kept, record("fact_check", who, now, **changes)]}

        second = [*piece()["people"], person("ada2", "editor", controller="person-ada")]
        for name, changes, code in (
            ("editorial_review", editorial(kind="editorial_sole_owner"), "SECOND_EDITOR_MISSING"),
            ("editorial_review", editorial(who="ada"), "NOT_INDEPENDENT"),
            ("editorial_review", editorial(who="ada2") | {"people": second}, "NOT_INDEPENDENT"),
            ("editorial_review", editorial(who="helper"), "NOT_A_PERSON"),
            ("editorial_review", editorial(who="nobody"), "NOT_A_PERSON"),
            ("editorial_review", editorial(role="scientific_reviewer"), "WRONG_ROLE"),
            ("editorial_review", editorial(kind="scientific_review"), "EVIDENCE_MISSING"),
            ("editorial_review", editorial(expires="2026-04-30T00:00:00Z"), "EVIDENCE_EXPIRED"),
            ("editorial_review", editorial(decided_at="2026-06-01T00:00:00Z"), "EVIDENCE_MISSING"),
            ("fact_check", facts("ada"), "NOT_INDEPENDENT"),
            ("fact_check", facts("helper"), "NOT_A_PERSON"),
            ("fact_check", facts("di", outcome="declined"), "NOT_ACCEPTED"),
            ("fact_check", facts("di", subject_digest=receipt("other")), "EVIDENCE_STALE"),
        ):
            with self.subTest(name, code=code):
                state, codes = self.stage(self.review(**changes), name)
                self.assertNotEqual(state, "done")
                self.assertIn(code, codes)

    def test_the_latest_run_of_the_checks_counts(self) -> None:
        now = digest_bytes(DRAFT.encode())
        later = seen("checks", "failure", now, at="2026-04-21T00:00:00Z")
        report = self.review(observations=[*piece()["observations"], later])
        self.assertEqual(self.stage(report, "checks"), ("open", ["NOT_ACCEPTED"]))

    def test_published_without_approval(self) -> None:
        report = self.review(decisions=[])
        self.assertEqual(self.problems(report), {"RELEASED_UNAPPROVED": "FAIL"})
        self.assertEqual(self.stage(report, "release")[0], "blocked")

    def test_monitoring_ends(self) -> None:
        report = self.review(as_of="2026-11-01T00:00:00Z")
        self.assertEqual(self.stage(report, "monitoring"), ("outdated", ["EVIDENCE_EXPIRED"]))

    def test_a_new_brief_reopens_the_outline(self) -> None:
        brief = piece()["brief"] | {"scope": "Two colonies"}
        report = self.review(brief=brief)
        self.assertEqual(self.stage(report, "outline"), ("outdated", ["EVIDENCE_STALE"]))
        self.assertNotEqual(ABOUT, "")


class Standards(Base):
    def test_machine_contribution_cannot_claim_human_origin(self) -> None:
        document = piece()
        document["contributions"][1] |= {"kind": "analysis", "origin": "human"}
        result = self.review(document)
        self.assertEqual(self.problems(result)["GENERATED_TEXT"], "FAIL")
        self.assertFalse(result["readiness"]["draft_ready"])

    def test_incomplete_or_unreadable_embargo_register_blocks_release(self) -> None:
        for value in (
            "tern-returns: &hold\n  embargo_until: 2026-06-01T00:00:00Z\n",
            "tern-returns:\n  embargo_until: 2026-06-01T00:00:00Z\nother: {}\nother: {}\n",
            "tern-returns:\n  embargo_block: true\n",
        ):
            with self.subTest(value=value):
                result = self.review(index=self.index(**{"_data/embargoes.yml": value}))
                self.assertIn("EMBARGO_CONFLICT", self.problems(result))
                self.assertFalse(result["readiness"]["published"])
                self.assertNotIn("2026-06-01", render(result))

    def test_unavailable_quote_keeps_the_exact_draft_open(self) -> None:
        missing = {
            "check": "quotation",
            "outcome": "UNKNOWN",
            "code": "CITATIONS_SOURCE_UNAVAILABLE",
            "detail": "",
            "line": 8,
        }
        result = self.review(found=dossier(DRAFT, missing))
        self.assertEqual(self.problems(result)["QUOTATION_UNVERIFIED"], "UNKNOWN")
        self.assertFalse(result["readiness"]["draft_ready"])

    def test_later_decline_overrides_same_persons_acceptance(self) -> None:
        document = piece()
        subject = digest_bytes(DRAFT.encode())
        declines = [
            record(
                "author_decision", "ada", subject, outcome="declined", at="2026-04-18T00:00:00Z"
            ),
            record("fact_check", "di", subject, outcome="declined", at="2026-04-18T00:00:00Z"),
        ]
        for ordered in (document["records"] + declines, declines + document["records"]):
            result = self.review(document | {"records": ordered})
            self.assertEqual(self.stage(result, "author_decision"), ("open", ["NOT_ACCEPTED"]))
            self.assertEqual(self.stage(result, "fact_check"), ("open", ["NOT_ACCEPTED"]))
            self.assertIn("RELEASED_UNAPPROVED", self.problems(result))

    def test_reviews_after_release_cannot_authorize_it_retroactively(self) -> None:
        document = piece()
        document["decisions"] = [
            d | {"decided_at": "2026-04-28T00:00:00Z"} for d in document["decisions"]
        ]
        result = self.review(document)
        self.assertTrue(result["readiness"]["reviewed"])
        self.assertEqual(self.problems(result)["RELEASED_UNAPPROVED"], "FAIL")
        self.assertFalse(result["readiness"]["published"])

    def blocked(self, draft: str, code: str, stage: str, **changes: Any) -> None:
        """The finding blocks the stage although every person approved this draft."""
        report = self.review(None, draft, **changes)
        self.assertEqual(self.problems(report).get(code), "FAIL", report["problems"])
        state, codes = self.stage(report, stage)
        self.assertEqual(state, "blocked")
        self.assertIn(code, codes)

    def test_generated_text_under_a_byline(self) -> None:
        machine = {"identity_ref": "person-helper", "kind": "analysis", "origin": "machine",
                   "evidence_digest": None}  # fmt: skip
        self.blocked(DRAFT, "GENERATED_TEXT", "draft",
                     contributions=[*piece()["contributions"], machine])  # fmt: skip
        for words in (
            "> AI research draft for Ada.",
            "<!-- The prose in this file was drafted by a chatbot. -->",
            "Prepared with AI assistance.",
        ):
            with self.subTest(words):
                self.blocked(DRAFT + "\n" + words + "\n", "GENERATED_TEXT", "draft")
        fine = DRAFT + "\nSpeech generated by a language model fooled two listeners.\n"
        self.assertEqual(self.problems(self.review(None, fine)), {})
        unknown = self.review(contributions=[])
        self.assertEqual(self.problems(unknown), {"ORIGIN_UNRECORDED": "UNKNOWN"})
        self.assertEqual(self.stage(unknown, "draft")[0], "open")

    def test_invented_quotation(self) -> None:
        def problem(code: str, outcome: str) -> dict[str, Any]:
            return {"check": "quotation", "outcome": outcome, "code": code, "detail": "",
                    "line": 9}  # fmt: skip

        interpretation = problem("CITATIONS_QUOTE_IS_INTERPRETATION", "FAIL")
        self.blocked(DRAFT, "QUOTATION_GENERATED", "draft", found=dossier(DRAFT, interpretation))
        differs = problem("CITATIONS_QUOTE_DIFFERS", "FAIL")
        self.blocked(DRAFT, "QUOTATION_UNVERIFIED", "draft", found=dossier(DRAFT, differs))
        machine = {"identity_ref": "person-helper", "kind": "quotation", "origin": "machine",
                   "evidence_digest": None}  # fmt: skip
        self.blocked(DRAFT, "QUOTATION_GENERATED", "draft",
                     contributions=[*piece()["contributions"], machine])  # fmt: skip
        uncited = problem("CITATIONS_QUOTE_UNCITED", "UNKNOWN")
        report = self.review(found=dossier(DRAFT, uncited))
        self.assertEqual(self.problems(report), {"QUOTATION_UNCITED": "UNKNOWN"})
        self.assertEqual(self.stage(report, "editorial_review")[0], "done")
        report = self.review(decisions=[], observations=[], found=dossier(DRAFT, uncited))
        self.assertIn("QUOTATION_UNCITED", self.stage(report, "editorial_review")[1])

    def test_a_dossier_of_another_draft_says_nothing(self) -> None:
        report = self.review(found=dossier(DRAFT + "x"))
        self.assertEqual(self.problems(report), {"DOSSIER_MISSING": "UNKNOWN"})
        self.assertEqual(self.stage(report, "fact_check")[0], "open")

    def test_ambiguous_attribution(self) -> None:
        for words in (
            "Critics argue that terns never return.",
            "The colony moved, experts say.",
            "A person familiar with the matter confirmed it.",
        ):
            with self.subTest(words):
                self.blocked(f"{DRAFT}\n{words}\n", "ATTRIBUTION_AMBIGUOUS", "draft")
        for words in (
            "A person familiar with the matter, who was not authorised to speak, confirmed it.",
            "Two observers agree on a checkpoint.",
            "Critics argue that terns never return.[^one]",
        ):
            with self.subTest(words):
                self.assertEqual(self.problems(self.review(None, f"{DRAFT}\n{words}\n")), {})

    def test_the_byline(self) -> None:
        for author in ("[ada, ben]", "nobody", ""):
            with self.subTest(author):
                draft = DRAFT.replace("author: ada", f"author: {author}")
                self.blocked(draft, "BYLINE_AMBIGUOUS", "draft")
        report = self.review(None, DRAFT.replace("author: ada", "author: ben"))
        self.assertEqual(self.problems(report)["AUTHOR_UNRECORDED"], "UNKNOWN")
        published = self.index(**{"_posts/2026-04-01-tern-returns.md":
                                  "---\nauthor: ben\n---\nText.\n"})  # fmt: skip
        self.blocked(DRAFT, "AUTHOR_CHANGED", "draft", index=published)

    def test_machine_art_needs_a_label(self) -> None:
        machine = [{"path": p, "origin": "machine"} for p in ("images/roof.svg", "images/tern.jpg")]
        self.blocked(DRAFT, "IMAGE_UNLABELLED", "editorial_review", illustrations=machine)
        figure = ('<figure><img src="/images/roof.svg" alt="Roof">'
                  "<figcaption>AI-generated illustration.</figcaption></figure>")  # fmt: skip
        draft = DRAFT.replace("![Terns on a roof](/images/roof.svg)", figure)
        self.assertEqual(self.problems(self.review(None, draft, illustrations=machine)), {})
        report = self.review(illustrations=[])
        self.assertEqual(self.problems(report), {"IMAGE_ORIGIN_UNRECORDED": "UNKNOWN"})
        self.assertEqual(self.stage(report, "editorial_review")[0], "open")

    def test_embargo(self) -> None:
        held = DRAFT.replace("section:", "embargo_until: 2026-06-01T00:00:00Z\nsection:")
        now = digest_bytes(held.encode())
        for kind, stage in (("preview", "release"), ("pull_request", "publication_pr")):
            with self.subTest(kind):
                self.blocked(held, "EMBARGOED_PREVIEW", stage,
                             observations=[seen(kind, "open", now)])  # fmt: skip
        private = self.review(None, held, observations=[seen("preview", "open", now, public=False)])
        self.assertEqual(self.problems(private), {"EMBARGO_ACTIVE": "UNKNOWN"})
        self.assertNotIn("2026-06-01", render(private).replace("tern", ""))
        after = self.review(None, held, as_of="2026-06-02T00:00:00Z")
        self.assertNotIn("EMBARGO_ACTIVE", self.problems(after))
        entry = "tern-returns:\n  embargo_until: 2026-07-01T00:00:00Z\n"
        both = self.review(None, held, index=self.index(**{"_data/embargoes.yml": entry}),
                           observations=[], as_of="2026-06-02T00:00:00Z")  # fmt: skip
        self.assertEqual(set(self.problems(both)), {"EMBARGO_CONFLICT", "EMBARGO_ACTIVE"})

    def test_disclosures(self) -> None:
        bare = self.index(**{"_authors/ada.md": "---\nslug: ada\n---\n"})
        self.assertEqual(self.problems(self.review(index=bare)), {"DISCLOSURES_MISSING": "UNKNOWN"})
        report = self.review(as_of="2026-09-01T00:00:00Z")
        self.assertEqual(self.problems(report), {"DISCLOSURES_OUTDATED": "UNKNOWN"})
        self.assertEqual(self.stage(report, "editorial_review")[0], "open")
        draft = DRAFT + "\nThe KELP token also moved.\n"
        report = self.review(None, draft)
        self.assertEqual(
            [(p["code"], p["where"], p["detail"]) for p in report["problems"]],
            [("EDITORIAL_CONFLICT_POSSIBLE", "_authors/ben.md:7", "KELP")],
        )

    def test_a_failed_fact_check(self) -> None:
        code, queue = self.queue()
        self.assertEqual(code, 3)
        document = piece(ARTICLE) | {"slug": "other"}
        report = review(
            ARTICLE.encode(),
            "draft.md",
            document,
            self.index(),
            AS_OF,
            dossier(ARTICLE),
            queue | {"article": digest_bytes(ARTICLE.encode())},
        )
        self.assertEqual(self.problems(report)["FACT_PROBLEM"], "FAIL")

    def queue(self) -> tuple[int, Any]:
        folder = FOLDER.parent / "factcheck"
        changed = self.tempdir() / "article.md"
        changed.write_text(ARTICLE.replace("of 41 ms", "of 97 ms"))
        return run_cli("factcheck", "review", str(changed), str(folder / "evidence.json"),
                       "--policy", str(folder / "policy.json"), "--as-of", AS_OF)  # fmt: skip


class Suggestions(Base):
    def test_existing_literature_search_adds_reading_leads_only_at_its_cutoff(self) -> None:
        from literature.corpus import AS_OF as SEARCH_AT
        from literature.corpus import FOLDER as LITERATURE

        code, matrix = run_cli(
            "literature",
            "search",
            str(LITERATURE),
            "--as-of",
            SEARCH_AT,
            "--policy",
            str(LITERATURE / "policy.json"),
            "latency",
            "--limit",
            "2",
        )
        self.assertEqual(code, 0)
        for at, status in ((SEARCH_AT, "recorded"), (AS_OF, "stale")):
            report = review(
                DRAFT.encode(), "draft.md", proposed(), self.index(), at, literature=matrix
            )
            leads = report["suggestions"]["literature"]
            self.assertEqual(leads["status"], status)
            expected = [r["work"] for r in matrix["rows"]] if at == SEARCH_AT else []
            self.assertEqual([r["work"] for r in leads["works"]], expected)
            self.assertFalse(report["readiness"]["approved"])

    def test_related_pieces_that_readers_can_see(self) -> None:
        found = self.review()["suggestions"]
        self.assertEqual(
            found["related"],
            [
                {
                    "path": "_posts/2026-01-01-tern-ballots.md",
                    "shared": ["paper:tern-original", "tag:quorum"],
                }
            ],
        )
        self.assertEqual([r["path"] for r in found["reading"]],
                         ["_lists/start.md", "_series/ballots.md"])  # fmt: skip
        early = self.review(as_of="2025-12-01T00:00:00Z")["suggestions"]
        self.assertEqual((early["related"], early["reading"]), ([], []))

    def test_sources_of_related_pieces(self) -> None:
        path = "_posts/2026-01-01-tern-ballots.md"
        index = self.index(**{path: DESK[path] + "\nSee [it](/papers/kelp-original/).\n"})
        self.assertEqual(self.review(index=index)["suggestions"]["sources"],
                         [{"paper": "kelp-original", "cited_by": ["tern-ballots"]}])  # fmt: skip

    def test_duplicate_topics(self) -> None:
        index = self.index(**{"_drafts/again.md": '---\ntitle: "The Terns of Tern Returns"\n---\n',
                              "_drafts/same.md": '---\ntitle: "Tern Returns"\n---\n'})  # fmt: skip
        self.assertEqual(self.review(index=index)["suggestions"]["possible_duplicates"], [
            {"path": "_drafts/again.md", "title_overlap_percent": 66, "published": False},
            {"path": "_drafts/same.md", "title_overlap_percent": 100, "published": False},
        ])  # fmt: skip

    def test_glossary(self) -> None:
        names = 'quorum:\n  display: Quorum\n  aliases: [voting set]\nlease:\n  display: Lease\n' \
                '  aliases: [voting set]\n'  # fmt: skip
        draft = DRAFT
        for slug, shown in (("gone", "gone"), ("quorum", "lease"), ("quorum", "the few"),
                            ("quorum", "quorums")):  # fmt: skip
            draft += f'\n<dfn data-term="{slug}">{shown}</dfn>\n'
        found = self.review(None, draft, index=self.index(**{"_data/glossary.yml": names}))
        self.assertEqual([(g["kind"], g["term"], g["other"])
                          for g in found["suggestions"]["glossary"]], [
            ("unknown_term", "gone", ""), ("names_another_term", "quorum", "lease"),
            ("other_wording", "quorum", ""), ("name_shared", "lease", "quorum"),
        ])  # fmt: skip


class CommandLine(Base):
    def test_fixtures_replay_and_exit_codes(self) -> None:
        self.assertEqual(read_tree(FOLDER), files())
        site = Repository(self, DESK)

        def run(name: str, *more: str) -> tuple[int, Any]:
            return run_cli("editorial", "review", str(site.root), "--revision", site.head,
                           str(FOLDER / "draft.md"), str(FOLDER / name), "--as-of", AS_OF,
                           "--citations", str(FOLDER / "citations.json"), *more)  # fmt: skip

        self.assertEqual(run("piece.json"), run("piece.json"))
        self.assertEqual(run("piece.json")[0], 0)
        self.assertEqual(run("proposed.json")[0], 4)
        text = self.tempdir() / "report.md"
        code, report = run("piece.json", "--text", str(text))
        self.assertEqual((code, text.read_text()), (0, render(report)))

    def test_text(self) -> None:
        text = render(self.review(proposed(), illustrations=[]))
        for words in ("This piece is **proposed**", "| Is it reviewed? | no |",
                      "Not known: `EDITORIAL_IMAGE_ORIGIN_UNRECORDED` at `images/roof.svg`.",
                      "It approves nothing."):  # fmt: skip
            self.assertIn(words, text)
        self.assertNotIn("terns returned", text)

    def test_survey_names_no_unpublished_piece(self) -> None:
        index = self.index(
            **{
                "_drafts/later.md": "---\nauthor: ada\n---\nAI research draft.\n",
                "_posts/2026-04-01-x.md": "---\nauthor: ada\n---\nCritics say so.\n",
            }
        )
        result = survey(index, AS_OF)
        self.assertEqual(result["pieces_with"]["held"]["EDITORIAL_GENERATED_TEXT"], 1)
        self.assertEqual(
            result["against_the_standards"],
            [{"code": "EDITORIAL_ATTRIBUTION_AMBIGUOUS", "where": "_posts/2026-04-01-x.md:4"}],
        )
        self.assertNotIn("_drafts", str(result))


if __name__ == "__main__":
    unittest.main()
