import json
import unittest
from collections.abc import Callable
from typing import Any

from citations.sources import (
    AS_OF,
    CONF,
    FOLDER,
    HELD,
    NOTE,
    NOTES,
    SECOND,
    V1,
    V2,
    files,
    policy,
    rule,
    text,
)
from index.repository import Repository
from oc.bibliography.library import load_library
from oc.bibliography.notes import read_notes
from oc.bibliography.places import Place
from oc.citations.article import read_article
from oc.citations.check import Checker, support_subject
from oc.citations.sources import Quotation, SourceText, read_texts
from oc.core.canonical import digest_bytes
from oc.core.interfaces import HumanDecision
from oc.core.offline import SnapshotPolicy
from oc_testing import Case, read_tree, run_cli

DOI = "https://doi.org/10.5555/tide.2025.7"
TITLE = "Tidewheel: View Changes Without Locks"


class Reviews:
    def __init__(self, subject: str, kind: str = "scientific_review") -> None:
        self.decision = HumanDecision(
            digest_bytes(b"receipt"),
            subject,
            kind,
            "scientific_reviewer",
            "fixture-scientist",
            AS_OF,
            None,
        )

    def decisions(self, subject_digest: str, as_of: str) -> list[HumanDecision]:
        return [self.decision] if subject_digest == self.decision.subject_digest else []


class Base(Case):
    def checker(self, *texts: dict[str, Any], rules: Any = None, **options: Any) -> Checker:
        library = load_library(FOLDER, AS_OF)
        rights = SnapshotPolicy(rules or policy())
        return Checker(library, read_texts(texts or (text(), SECOND)), rights, rights.revision,
                       notes=read_notes(NOTES, library), **options)  # fmt: skip

    def one(self, sentence: str, note: str, *texts: Any, **options: Any) -> dict[str, Any]:
        article = read_article(f"{sentence}\n\n[^a]: {note}\n".encode())
        return self.checker(*texts, **options).dossier(article)["citations"][0]

    def expect(self, result: dict[str, Any], outcome: str, code: str | None = None) -> None:
        codes = {c["code"] for c in result["checks"]} - {None}
        self.assertEqual(result["outcome"], outcome, codes)
        self.assertEqual(result["support_code"], "CITATIONS_SUPPORT_PENDING")
        if code:
            self.assertIn("CITATIONS_" + code, codes)


class Reading(Case):
    def test_footnotes_quotes_and_code(self) -> None:
        article = read_article(files()["article.md"])
        self.assertEqual([r.note for r in article.references], ["tide", "proof", "table", "second"])
        first = article.references[0]
        self.assertEqual((first.names, first.years, [str(p) for p in first.places]),
                         ("Ada Quill and Bo Rånd", ("2025",), ["section 3.1"]))  # fmt: skip
        quotes = [(q.text, q.line, q.notes) for s in article.sentences for q in s.quotes]
        self.assertEqual(quotes, [
            ("the leader never waits for a lock.", 5, ("tide",)),
            ("we now assume synchrony", 9, ("second",)),
        ])  # fmt: skip
        self.assertEqual([(s.start_line, s.end_line) for s in article.sentences],
                         [(5, 5), (5, 6), (8, 8), (8, 9)])  # fmt: skip

    def test_prose_before_a_link_is_not_a_name(self) -> None:
        for line, names in (
            ("The [paper](https://e.example/a) says so.", ""),
            ("For the idea, see [here](https://e.example/a).", ""),
            ("Maofan Yin et al., [HotStuff, version 6](https://arxiv.org/abs/1803.05069v6), 2019",
             "Maofan Yin et al."),
            ("Ludwig van Rijn, Ada Quill, and Bo Rånd, [T](https://e.example/a)",
             "Ludwig van Rijn, Ada Quill, and Bo Rånd"),
        ):  # fmt: skip
            with self.subTest(line):
                reference = read_article(f"[^a]: {line}".encode()).references[0]
                self.assertEqual(reference.names, names)
        self.assertIsNone(reference.revision)

    def test_consultation_dates_are_not_publication_dates(self) -> None:
        note = "[^a]: A B, [T](https://e.example/a), 2019. Consulted 3 December 2026."
        self.assertEqual(read_article(note.encode()).references[0].years, ("2019",))

    def test_displayed_quotation(self) -> None:
        article = read_article(
            b"> The leader never\n> waits.[^a]\n\n[^a]: [T](https://e.example/a)"
        )
        self.assertEqual(article.sentences[0].quotes[0].text, "The leader never waits.")


class Outcomes(Base):
    def test_clean_article(self) -> None:
        code, result = run_cli(
            "citations",
            "check",
            str(FOLDER / "article.md"),
            str(FOLDER),
            "--policy",
            str(FOLDER / "policy.json"),
            "--as-of",
            AS_OF,
        )
        self.assertEqual(code, 4)  # every citation still needs a person
        self.assertEqual([c["outcome"] for c in result["citations"]], ["verified_locator"] * 4)
        self.assertEqual({c["support_code"] for c in result["citations"]},
                         {"CITATIONS_SUPPORT_PENDING"})  # fmt: skip
        self.assertEqual(result["problems"], [])
        self.assertEqual(result["citations"][0]["excerpts"][0]["text"],
                         "the leader never waits for a lock")  # fmt: skip
        self.assertIsNone(result["citations"][3]["excerpts"][0]["text"])  # may not be passed on
        self.assertEqual(read_tree(FOLDER), files())

    def test_doi_aliases_reach_one_version(self) -> None:
        for url in (
            DOI,
            "http://dx.doi.org/10.5555/TIDE.2025.7",
            "https://library.example/tide/7.pdf",
        ):
            result = self.one("X.[^a]", f"[{TITLE}]({url}), Section 1.")
            self.assertEqual(result["version"], CONF)
            self.expect(result, "verified_locator")

    def test_a_title_alone_never_passes(self) -> None:
        self.expect(self.one("X.[^a]", f"Ada Quill, {TITLE}, 2025, Section 1."),
                    "pending_interpretation", "TITLE_ONLY")  # fmt: skip
        self.expect(self.one("X.[^a]", f"[{TITLE}](https://mirror.example/tide.pdf), Section 1."),
                    "inaccessible", "SOURCE_UNKNOWN")  # fmt: skip
        self.expect(self.one("X.[^a]", f"[Tidewheel-F: Fast View Changes]({DOI}), Section 1."),
                    "mismatch", "TITLE_OF_ANOTHER")  # fmt: skip

    def test_our_annotation_is_not_the_work(self) -> None:
        pages = {"/papers/tide/": "https://library.example/tide/7.pdf"}
        for url in ("/papers/tide/", "https://onconsensus.com/papers/tide"):
            result = self.one("X.[^a]", f"Ada Quill, [{TITLE}]({url}), 2025.", local_pages=pages)
            self.expect(result, "mismatch", "LOCAL_PERMALINK")
            self.assertEqual(result["checks"][0]["detail"], pages["/papers/tide/"])
        self.expect(self.one("X.[^a]", "See [our reading guide](/papers/tide/)."),
                    "pending_interpretation", "LOCAL_REFERENCE")  # fmt: skip

    def test_places(self) -> None:
        for place, outcome, code in (
            ("p. 9", "mismatch", "PLACE_MISSING"),
            ("Table 9", "mismatch", "PLACE_MISSING"),
            ("Section 3", "verified_locator", None),
            ("pp. 2–3", "verified_locator", None),
            ("pp. 3–9", "mismatch", "PLACE_MISSING"),
            ("Figure 1", "pending_interpretation", "PLACE_NOT_INDEXED"),
            ("“The common case”", "verified_locator", None),
            ("", "pending_interpretation", "PLACE_UNSTATED"),
        ):
            with self.subTest(place):
                self.expect(self.one("X.[^a]", f"[{TITLE}]({DOI}), 2025, {place}."), outcome, code)

    def test_the_wrong_table(self) -> None:
        note = f"[{TITLE}]({DOI}), 2025, Table 1."
        self.expect(self.one("The median was 1250 ms.[^a]", note), "mismatch", "VALUE_ELSEWHERE")
        self.expect(self.one("The median was 43 ms.[^a]", note),
                    "pending_interpretation", "VALUE_NOT_FOUND")  # fmt: skip

    def test_quotations(self) -> None:
        for quote, outcome, code in (
            ("the leader never waits for a lock", "verified_locator", None),
            ("the leader … waits for a lock", "verified_locator", None),
            ("[A] leader never waits", "verified_locator", None),
            ("it does not follow that recovery is fast", "mismatch", "QUOTE_PARTIAL"),
            ("It does not follow that recovery is fast", "verified_locator", None),
            ("the leader never waits for a loc", "mismatch", "QUOTE_PARTIAL"),
            ("the leader never waits for any message at all", "mismatch", "QUOTE_PARTIAL"),
            ("the leader sometimes waits", "mismatch", "QUOTE_PARTIAL"),
            ("a wholly different statement about speed", "mismatch", "QUOTE_DIFFERS"),
            ("Agreement holds if a majority is honest", "mismatch", "QUOTE_ELSEWHERE"),
            ("we now assume synchrony", "wrong_version", "QUOTE_OTHER_VERSION"),
            ("…", "mismatch", "QUOTE_DIFFERS"),
        ):
            with self.subTest(quote):
                note = f"[{TITLE}]({DOI}), 2025, Section 3.1."
                self.expect(self.one(f"They say “{quote}.”[^a]", note), outcome, code)

    def test_two_notes_after_one_quotation(self) -> None:
        result = self.one(
            "They say “words from nowhere at all.”[^a][^b]",
            f"[{TITLE}]({DOI}), Section 3.1.\n[^b]: [T](https://e.example/b)",
        )
        self.expect(result, "pending_interpretation", "ATTRIBUTION_AMBIGUOUS")

    def test_names_and_years(self) -> None:
        note = "{}, [{}]({}), {}, Section 1."
        for names, year, outcome, code in (
            ("Ada Quill and Bo Rand", 2025, "verified_locator", None),
            ("Quill et al.", 2025, "verified_locator", None),
            ("Cy Moss", 2025, "mismatch", "AUTHOR_MISMATCH"),
            ("Ada Quill", 1999, "mismatch", "DATE_MISMATCH"),
        ):
            with self.subTest(names):
                self.expect(self.one("X.[^a]", note.format(names, TITLE, DOI, year)), outcome, code)


class Versions(Base):
    def test_a_changed_preprint(self) -> None:
        url = "https://arxiv.org/abs/9912.00001"
        for address, outcome, code in (
            (url + "v2", "verified_locator", None),
            (url + "v1", "wrong_version", "OTHER_VERSION_HELD"),
            (url, "pending_interpretation", "VERSION_UNSTATED"),
        ):
            result = self.one("They “now assume synchrony.”[^a]", f"[{TITLE}]({address}), p. 2.")
            self.expect(result, outcome, code)
        self.expect(self.one("X.[^a]", f"[{TITLE}, version 1]({url}v2), p. 2."),
                    "wrong_version", "VERSION_MISMATCH")  # fmt: skip
        stated = self.one("X.[^a]", f"[{TITLE}, version 2]({url}), p. 2.")
        self.assertEqual(stated["version"], V2)

    def test_text_of_an_older_copy(self) -> None:
        old = text(digest=digest_bytes(b"older copy"))
        self.expect(self.one("X.[^a]", f"[{TITLE}]({DOI}), Section 1.", old),
                    "wrong_version", "TEXT_STALE")  # fmt: skip

    def test_an_unavailable_original(self) -> None:
        note = "[Tidewheel-F: Fast View Changes](https://doi.org/10.5555/fast.2025.3), p. 2."
        self.expect(self.one("They say “anything at all here.”[^a]", note),
                    "inaccessible", "COPY_UNAVAILABLE")  # fmt: skip

    def test_text_without_permission_is_not_read(self) -> None:
        nothing = {"schema_version": "1.0", "project": "onconsensus", "rules": []}
        result = self.one("They say “the leader never waits.”[^a]",
                          f"[{TITLE}]({DOI}), Section 3.1.", rules=nothing)  # fmt: skip
        self.assertEqual((result["outcome"], result["excerpts"], result["source_digest"]),
                         ("inaccessible", [], None))  # fmt: skip

    def test_a_scan_cannot_disprove_a_quotation(self) -> None:
        self.expect(self.one("They say “the leader never w4its.”[^a]",
                             f"[{TITLE}]({DOI}), Section 3.1.", text(method="scan")),
                    "pending_interpretation", "SCAN_UNCERTAIN")  # fmt: skip


class Authority(Base):
    def test_only_a_source_makes_a_quotation(self) -> None:
        source = SourceText(text())
        found = source.find("never waits")
        assert found is not None
        self.assertEqual((found.version, found.text), (CONF, "never waits"))
        part = source.parts[0]
        forge: Callable[..., Any] = Quotation
        self.assertRaises(TypeError, forge, object(), source, part, NOTE, False)
        self.assertIsNone(source.find(NOTE))
        self.assertReason("SCHEMA_INVALID", SourceText, text(method="model_summary"))

    def test_an_interpretation_in_quotation_marks(self) -> None:
        self.expect(self.one(f"They say “{NOTE}”[^a]", f"[{TITLE}]({DOI}), Section 3.1."),
                    "mismatch", "QUOTE_IS_INTERPRETATION")  # fmt: skip

    def test_support_needs_a_decision_about_exactly_this(self) -> None:
        sentence, note = "Agreement needs a majority.", f"[{TITLE}]({DOI}), Theorem 2."
        subject = support_subject(sentence, CONF, HELD["digest"], "theorem 2")

        def state(words: str, reviews: Reviews) -> str:
            return self.one(words + "[^a]", note, reviews=reviews)["support"][0]["state"]

        self.assertEqual(state(sentence, Reviews(subject)), "decided")
        self.assertEqual(state("Agreement needs no majority.", Reviews(subject)), "pending")
        self.assertEqual(state(sentence, Reviews(subject, "editorial_acceptance")), "pending")

    def test_excerpts_follow_the_right_to_pass_them_on(self) -> None:
        args = ("They say “the leader never waits.”[^a]", f"[{TITLE}]({DOI}), Section 3.1.")
        self.assertIsNone(self.one(*args)["excerpts"][0]["text"])
        allowed = policy(rule(HELD["source_id"], "redistribute"))
        self.assertEqual(self.one(*args, rules=allowed)["excerpts"][0]["text"],
                         "the leader never waits")  # fmt: skip


class Whole(Base):
    def test_notes_and_uncited_quotations(self) -> None:
        article = read_article(
            b'She said "five plain words stand here" today. More.[^gone]\n\n'
            b"[^a]: [T](https://e.example/a)\n[^a]: [U](https://e.example/b)\n"
        )
        problems = [(p["code"], p["line"]) for p in self.checker().dossier(article)["problems"]]
        self.assertEqual(problems, [
            ("CITATIONS_NOTE_REPEATED", 4), ("CITATIONS_NOTE_MISSING", 1),
            ("CITATIONS_NOTE_UNUSED", 3), ("CITATIONS_QUOTE_UNCITED", 1),
        ])  # fmt: skip

    def test_a_missing_note_is_refused_on_the_command_line(self) -> None:
        path = self.tempdir() / "a.md"
        path.write_text("X.[^gone]\n")
        self.assertEqual(run_cli("citations", "check", str(path), str(FOLDER), "--policy",
                                 str(FOLDER / "policy.json"), "--as-of", AS_OF)[0], 3)  # fmt: skip

    def test_survey_leaves_out_held_pages(self) -> None:
        site = Repository(self)
        args = ("citations", "survey", str(site.root), "--revision", site.head, "--as-of", AS_OF)
        first = run_cli(*args)
        self.assertEqual(first, run_cli(*args))
        paths = [p["path"] for p in first[1]["pages"]]
        self.assertFalse([p for p in paths if "_drafts" in p])
        self.assertTrue(paths)

    def test_ranges(self) -> None:
        source = SourceText(text())
        self.assertIs(source.has(Place("page", "1", "3")), True)
        self.assertIs(source.has(Place("page", "3", "4")), False)
        self.assertIsNone(source.has(Place("figure", "1", "1")))
        self.assertNotIn(V1, json.dumps(text()))


if __name__ == "__main__":
    unittest.main()
