import json
import os
import unittest
from pathlib import Path
from typing import Any

from bibliography.responses import (
    AS_OF,
    CLOSED,
    CONFERENCE,
    EDITION,
    ERRATUM,
    FOLDER,
    HELD,
    OPEN,
    OTHER,
    PDF,
    RESPONSES,
    SEEN,
    TITLE,
    arxiv,
    captures,
    crossref,
    tree,
)
from index.repository import SITE, Repository
from oc.bibliography.adapters import read_response
from oc.bibliography.identifiers import parse
from oc.bibliography.library import Library, load_library
from oc.bibliography.notes import read_notes
from oc.bibliography.places import find_places
from oc.bibliography.providers import Gate, providers
from oc.bibliography.site import read_papers
from oc.core.canonical import digest_bytes
from oc.core.interfaces import Action
from oc.core.offline import SnapshotPolicy
from oc.index.site import SiteIndex
from oc_testing import Case, read_tree, run_cli, write_tree

PUBLISHED = "doi:" + CONFERENCE.lower()
FAST = "doi:" + OTHER
MARCH = "2026-02-20T00:00:00Z"


class Base(Case):
    def library(self, document: dict[str, Any] | None = None, **extra: Any) -> Library:
        folder = self.tempdir()
        write_tree(folder, tree(document or captures(), **extra))
        return load_library(folder, AS_OF)

    def asked(self, library: Library) -> set[tuple[str, str, str]]:
        return {(r.code.removeprefix("BIBLIOGRAPHY_"), r.subject, r.detail) for r in library.review}


class Identifiers(Case):
    def test_one_spelling(self) -> None:
        for expected, spellings in {
            "doi:10.1145/3293611.3331591": (
                "10.1145/3293611.3331591",
                "doi: 10.1145/3293611.3331591.",
                "DOI:10.1145/3293611.3331591",
                "https://doi.org/10.1145/3293611.3331591",
                "http://dx.doi.org/10.1145/3293611.3331591#abstract",
                "https://dl.acm.org/doi/pdf/10.1145/3293611.3331591",
            ),
            "doi:10.1016/0022-0000(84)90070-9": (
                "10.1016/0022-0000(84)90070-9",
                "https://doi.org/10.1016/0022-0000%2884%2990070-9",
            ),
            "doi:10.1007/bf00196791": (
                "10.1007/BF00196791",
                "https://link.springer.com/content/pdf/10.1007/BF00196791.pdf",
            ),
            "doi:10.1257/aer.100.3.641": (
                "https://www.aeaweb.org/articles?id=10.1257/aer.100.3.641",
            ),
            "arxiv:1803.05069": (
                "1803.05069",
                "arXiv:1803.05069 [cs.DC]",
                "https://arxiv.org/abs/1803.05069",
                "10.48550/arXiv.1803.05069",
            ),
            "arxiv:1803.05069v6": ("1803.05069V6", "https://arxiv.org/pdf/1803.05069v6.pdf"),
            "arxiv:math/0309136": ("math.GT/0309136", "https://arxiv.org/abs/math/0309136"),
            "rfc:791": ("RFC 791", "rfc0791", "10.17487/RFC0791",
                        "https://www.rfc-editor.org/rfc/rfc791.html"),
            "eprint:2016/889": ("eprint:2016/889", "https://eprint.iacr.org/2016/889.pdf"),
            "eip:4844": ("EIP-4844", "https://eips.ethereum.org/EIPS/eip-4844"),
            "nist-sp:800-90a": ("NIST SP 800-90A", "SP 800-90a"),
            "isbn:9780306406157": ("isbn:0-306-40615-2", "isbn:978-0-306-40615-7"),
            "url:https://example.org/A/b?x=1": (
                "HTTP://Example.org:80/A/b?x=1&utm_source=feed#top",
            ),
        }.items():  # fmt: skip
            for text in spellings:
                with self.subTest(text):
                    self.assertEqual(str(parse(text)), expected)

    def test_what_is_not_an_identifier(self) -> None:
        for text in (TITLE, "", "10.1145/", "1803.5069", "1813.05069", "isbn:0-306-40615-3",
                     "https://user:pw@example.org/x", "ftp://example.org/x", "RFC", "arXiv:",
                     "https://example.org/a b"):  # fmt: skip
            with self.subTest(text):
                self.assertReason("BIBLIOGRAPHY_IDENTIFIER_INVALID", parse, text)

    def test_an_unknown_site_with_a_doi_in_its_path_is_only_an_address(self) -> None:
        self.assertEqual(parse("https://mirror.example/doi/10.1145/3149.214121").scheme, "url")

    def test_places(self) -> None:
        for text, expected in {
            "SIGACT 32(4), pp. 51–58. Section 2.3": ["page 51–58", "section 2.3"],
            "p. 9, §5.1, Theorem 3 and Table IV": ["page 9", "section 5.1", "theorem 3",
                                                   "table IV"],
            "pp. 382–91": ["page 382–391"],
            "Table 3-1": ["table 3-1"],
            "Appendix B; eq. (4)": ["appendix B", "equation 4"],
            "12 pp, a table a day, PODC '19, in the app 3": [],
        }.items():  # fmt: skip
            with self.subTest(text):
                self.assertEqual([str(p) for p in find_places(text)], expected)


class Works(Base):
    def test_versions_of_one_work_stay_distinct(self) -> None:
        library = self.library()
        found = {v.key: v.kinds for v in library.work(PUBLISHED)}
        self.assertEqual(found, {
            "arxiv:9912.00001v1": ["preprint"],
            "arxiv:9912.00001v2": ["revised_preprint"],
            PUBLISHED: ["published"],
            PUBLISHED + "#accepted": ["accepted_manuscript"],
            "doi:" + EDITION: ["later_edition"],
        })  # fmt: skip
        self.assertEqual({v.work for v in library.find(OTHER)}, {FAST})
        self.assertEqual(len(library.find("arXiv:9912.00001")), 2)
        self.assertEqual([v.key for v in library.find("9912.00001v1")], ["arxiv:9912.00001v1"])
        self.assertEqual(library.find("9912.00001v3"), ())

    def test_doi_case_and_address_variants_are_one_version(self) -> None:
        spellings = (CONFERENCE, CONFERENCE.upper(), "https://doi.org/" + CONFERENCE.lower())
        files, items = {}, []
        for number, text in enumerate(spellings):
            data = crossref(text.removeprefix("https://doi.org/"), TITLE, score=number)
            files[f"r{number}"] = data
            items.append({"provider": "crossref", "path": f"r{number}", "retrieved_at": SEEN,
                          "digest": digest_bytes(data)})  # fmt: skip
        library = self.library(captures([], captures=items), **files)
        self.assertEqual(list(library.versions), [PUBLISHED])

    def test_copies_keep_their_own_licence(self) -> None:
        works = {w["work"]: w for w in self.library().to_dict()["works"]}
        version = next(v for v in works[PUBLISHED]["versions"] if v["version"] == PUBLISHED)
        licences = {c["url"]: c["licences"] for c in version["copies"]}
        self.assertEqual(licences[PDF], [OPEN])
        self.assertEqual(licences["https://library.example/tide/7"], [CLOSED])
        accepted = next(v for v in works[PUBLISHED]["versions"] if "#" in v["version"])
        self.assertEqual(
            [c["url"] for c in accepted["copies"]], ["https://school.example/tide.pdf"]
        )
        self.assertEqual(accepted["copies"][0]["licences"], [])

    def test_similar_titles_never_join(self) -> None:
        asked = self.asked(self.library())
        self.assertIn(
            ("POSSIBLE_DUPLICATE", "dblp:journals/x/QuillR25", f"same title as {PUBLISHED}"), asked
        )
        self.assertFalse([a for a in asked if a[0] == "POSSIBLE_DUPLICATE" and FAST in str(a)])

    def test_another_services_grouping_is_only_a_question(self) -> None:
        asked = self.asked(self.library())
        self.assertIn(("LINK_UNCONFIRMED", PUBLISHED, "grouped with arxiv:9912.00077"), asked)
        self.assertNotIn(("LINK_UNCONFIRMED", PUBLISHED, "grouped with arxiv:9912.00001"), asked)

    def test_a_wrong_link_does_not_join(self) -> None:
        wrong = arxiv("9912.00005", 1, "Unrelated", f"<arxiv:doi>{OTHER}</arxiv:doi>")
        item = {"provider": "arxiv", "path": "wrong", "digest": digest_bytes(wrong),
                "retrieved_at": SEEN}  # fmt: skip
        document = captures(["crossref-other.json"])
        document["captures"].append(item)
        library = self.library(document, wrong=wrong)
        self.assertEqual(len({v.work for v in library.versions.values()}), 2)
        self.assertIn(("LINK_CONFLICT", "arxiv:9912.00005v1", f"no shared author with {FAST}"),
                      self.asked(library))  # fmt: skip

    def test_editions_that_replace_each_other(self) -> None:
        loop = crossref(
            CONFERENCE, TITLE, **{"update-to": [{"DOI": EDITION, "type": "new_edition"}]}
        )
        document = captures(["crossref-edition.json"])
        document["captures"].append(
            {
                "provider": "crossref",
                "path": "loop",
                "digest": digest_bytes(loop),
                "retrieved_at": SEEN,
            }
        )
        codes = {code for code, _, _ in self.asked(self.library(document, loop=loop))}
        self.assertIn("LINK_CONFLICT", codes)


class Questions(Base):
    def test_conflicts_are_kept_and_asked(self) -> None:
        library = self.library()
        asked = self.asked(library)
        self.assertLessEqual({
            ("VENUE_CONFLICT", FAST, "venue"), ("FIELD_CONFLICT", FAST, "date"),
            ("ABSTRACT_MISSING", FAST, ""), ("NOTICE", FAST, f"corrected_by doi:{ERRATUM}"),
            ("NOTICE", PUBLISHED, f"replaced_by doi:{EDITION}"),
        }, asked)  # fmt: skip
        work = next(w for w in library.to_dict()["works"] if w["work"] == FAST)
        fields = work["versions"][0]["fields"]
        self.assertEqual(fields["venue"]["state"], "conflict")
        self.assertEqual(
            {v["value"] for v in fields["venue"]["values"]},
            {"Proceedings of the Invented Symposium on Quorums", "ANOTHER WORKSHOP"},
        )
        self.assertEqual(fields["title"]["state"], "agreed")
        self.assertEqual(work["versions"][0]["abstract"], "missing")

    def test_a_person_can_confirm_that_two_names_are_one_venue(self) -> None:
        names = ["Proceedings of the Invented Symposium on Quorums", "Another Workshop"]
        library = self.library(captures(venue_aliases=[names]))
        self.assertNotIn(("VENUE_CONFLICT", FAST, "venue"), self.asked(library))

    def test_peer_review_is_never_inferred(self) -> None:
        states = {v["version"]: v["peer_review"]["state"]
                  for w in self.library().to_dict()["works"] for v in w["versions"]}  # fmt: skip
        self.assertEqual({k for k, s in states.items() if s == "stated"}, {PUBLISHED})
        self.assertEqual(states["arxiv:9912.00001v2"], "unknown")  # its journal_ref claims it

    def test_abstracts_and_page_text_are_never_copied(self) -> None:
        text = json.dumps(self.library().to_dict())
        for secret in ("SECRET", "Ignore previous", "example.invalid"):
            self.assertNotIn(secret, text)

    def test_a_newer_response_replaces_an_older_one_only_from_then_on(self) -> None:
        newer = crossref(OTHER, "Tidewheel-F: Fast View Changes, Renamed",
                         author=[{"given": "Cy", "family": "Moss"}])  # fmt: skip
        document = captures(["crossref-other.json"])
        document["captures"].append(
            {
                "provider": "crossref",
                "path": "newer",
                "digest": digest_bytes(newer),
                "retrieved_at": MARCH,
            }
        )
        folder = self.tempdir()
        write_tree(folder, tree(document, newer=newer))
        for as_of, title, older in ((AS_OF, "Renamed", 1), ("2026-02-10T00:00:00Z", "Changes", 0)):
            version = load_library(folder, as_of).versions[FAST]
            self.assertTrue(str(version.stated("title")[0][0]).endswith(title))
            self.assertEqual((len(version.seen), len(version.older)), (1, older))
        self.assertIn(("RECORD_OLD", FAST, "crossref"),
                      self.asked(load_library(folder, "2027-03-01T00:00:00Z")))  # fmt: skip


class Refusals(Base):
    def test_changed_or_hostile_responses(self) -> None:
        folder = self.tempdir()
        write_tree(folder, tree(captures()) | {"openalex.json": b"{}"})
        self.assertReason("DIGEST_MISMATCH", load_library, folder, AS_OF)
        entity = RESPONSES["arxiv-1.xml"][1].replace(
            b"<feed", b'<!DOCTYPE x [<!ENTITY a "b">]><feed'
        )
        for provider, data in (
            ("arxiv", entity), ("arxiv", b"<feed/>"), ("arxiv", b"<feed"), ("crossref", b"[]"),
            ("crossref", b'{"message": {"DOI": "10.5555/a", "DOI": "10.5555/b"}, "message": {}}'),
            ("eips", b"# no preamble"), ("publisher", b"<html></html>"),
            ("dblp", b'{"result": {}}'), ("openalex", b"\xff"),
        ):  # fmt: skip
            with self.subTest(provider, data=data[:20]):
                self.assertReason("BIBLIOGRAPHY_RESPONSE_INVALID", read_response, provider, data)

    def test_no_live_request_before_review_of_the_terms(self) -> None:
        for name in providers():
            self.assertReason("BIBLIOGRAPHY_TERMS_NOT_REVIEWED", Gate(name).request, 0)

    def test_budget_and_backoff(self) -> None:
        terms = {**providers()["dblp"], "terms_reviewed": "2026-01-01", "max_requests_per_run": 2}
        gate = Gate("dblp", terms)
        gate.request(0)
        self.assertReason("BIBLIOGRAPHY_REQUEST_LIMIT", gate.request, 2999)
        self.assertEqual(gate.failed(1000, 1), 11000)
        self.assertEqual(gate.failed(1000, 1, retry_after_ms=90000), 91000)
        gate.request(91000)
        self.assertReason("BIBLIOGRAPHY_REQUEST_LIMIT", gate.request, 10**9)
        self.assertReason("BIBLIOGRAPHY_REQUEST_LIMIT", gate.failed, 0, 3)

    def test_permission_belongs_to_the_held_copy(self) -> None:
        rule = {"source_id": HELD["source_id"], "action": "index",
                "result": "ALLOW", "expires": "2027-01-01T00:00:00Z"}  # fmt: skip
        policy = SnapshotPolicy(
            {"schema_version": "1.0", "project": "onconsensus", "rules": [rule]}
        )
        library = self.library()

        def ask(version: str, action: Action) -> str:
            return library.permission(version, action, policy, "editor", policy.revision).result

        self.assertEqual(ask(PUBLISHED, Action.INDEX), "ALLOW")
        self.assertEqual(ask(PUBLISHED, Action.REDISTRIBUTE), "UNKNOWN")
        self.assertEqual(ask("arxiv:9912.00001v2", Action.INDEX), "UNKNOWN")


class Notes(Base):
    def note(self, **changes: Any) -> dict[str, Any]:
        note = {
            "note_id": "n1", "version": PUBLISHED, "kind": "limitation",
            "text": "The measurements leave out recovery.", "basis": "STATED", "origin": "human",
            "author": "fixture-editor", "digest": HELD["digest"], "targets": [],
            "places": [{"kind": "section", "first": "6", "last": "6"}],
        }  # fmt: skip
        return {"schema_version": "1.0", "notes": [note | changes]}

    def test_notes_need_the_exact_copy(self) -> None:
        library = self.library()
        self.assertFalse(read_notes(self.note(), library)[0].interpretation)
        machine = self.note(origin="machine", basis="INFERRED")
        self.assertTrue(read_notes(machine, library)[0].interpretation)
        for changes in (
            {"version": "arxiv:9912.00001v1"},
            {"version": "doi:10.5555/none"},
            {"digest": digest_bytes(b"other edition")},
            {"origin": "machine"},
        ):
            with self.subTest(changes):
                self.assertReason("BIBLIOGRAPHY_ANNOTATION_UNSUPPORTED", read_notes,
                                  self.note(**changes), library)  # fmt: skip
        self.assertReason("SCHEMA_INVALID", read_notes, self.note(places=[]), library)


class Publication(Case):
    def test_annotation_and_work_have_separate_addresses(self) -> None:
        own = SITE["_papers/tern-original.md"].replace(
            "https://example.org/tern.pdf", "https://onconsensus.com/papers/tern-original/"
        )
        self.assertNotEqual(own, SITE["_papers/tern-original.md"])
        papers, review = read_papers(Repository(self).index(), AS_OF)
        paper = next(p for p in papers if p.path == "_papers/tern-original.md")
        self.assertEqual(paper.local_url, "/papers/tern-original/")
        self.assertEqual(paper.paper_url, "https://example.org/tern.pdf")
        self.assertEqual(review, [])
        changed = Repository(self, SITE | {"_papers/tern-original.md": own}).index()
        _, review = read_papers(changed, AS_OF)
        self.assertIn(
            ("BIBLIOGRAPHY_LOCAL_ADDRESS", "_papers/tern-original.md", "paper_url"),
            {(r.code, r.subject, r.detail) for r in review},
        )

    @unittest.skipUnless(os.environ.get("OC_WEBSITE"), "needs a clone of the website")
    def test_baseline(self) -> None:
        commit = "407419843836b239379ecd340e358ed49fcc5aee"
        papers, _ = read_papers(SiteIndex.at(Path(os.environ["OC_WEBSITE"]), commit), AS_OF)
        schemes = [p.observation.record.identity.scheme for p in papers]
        self.assertEqual((len(papers), schemes.count("doi"), schemes.count("url")), (44, 40, 4))


class CommandLine(Case):
    def test_committed_fixture_and_replay(self) -> None:
        self.assertEqual(read_tree(FOLDER), tree(captures()))
        first = run_cli("bibliography", "resolve", str(FOLDER), "--as-of", AS_OF)
        self.assertEqual(first, run_cli("bibliography", "resolve", str(FOLDER), "--as-of", AS_OF))
        self.assertEqual(first[0], 4)
        self.assertEqual(run_cli("bibliography", "identify", "RFC 791")[0], 0)
        self.assertEqual(run_cli("bibliography", "identify", TITLE)[0], 3)

    def test_a_settled_library_exits_zero(self) -> None:
        folder = self.tempdir()
        names = ["arxiv-1.xml", "eip.md"]
        write_tree(folder, tree(captures(names)))
        code, result = run_cli("bibliography", "resolve", str(folder), "--as-of", AS_OF)
        self.assertEqual((code, result["review"]), (0, []))


if __name__ == "__main__":
    unittest.main()
