import json
import unittest
from pathlib import Path
from typing import Any

from index.repository import SITE
from literature.corpus import AS_OF, FOLDER, NOTES, doi, files, source, version
from oc.bibliography.identifiers import Identifier
from oc.core.canonical import digest_bytes, load_file
from oc.core.contracts import Budget, Locator, SourceRef, Task
from oc.core.interfaces import RetrievalHit, RetrievalResult, Retriever
from oc.core.offline import SnapshotPolicy
from oc.literature.corpus import Corpus, load_corpus
from oc.literature.question import Lexicon, glossary_terms, read_question
from oc.literature.search import RecordedReranker, Search
from oc_testing import Case, read_tree, run_cli, write_tree

LATENCY = "Does Tidewheel lower latency?"


def corpus(folder: Path = FOLDER) -> Corpus:
    policy = SnapshotPolicy.load(folder / "policy.json")
    return load_corpus(folder, AS_OF, policy, policy.revision)


def works(result: dict[str, Any]) -> list[str]:
    return [row["work"] for row in result["rows"]]


def against(result: dict[str, Any]) -> dict[str, bool]:
    return {item["note"]["note_id"]: item["ranked"] for item in result["against"]}


class Questions(Case):
    def test_parts(self) -> None:
        text = (
            "Does Tidewheel-F cut latency in small groups under asynchronous networks as of 2024?"
        )
        found = read_question(text, corpus().lexicon).to_dict()
        self.assertEqual(found["facets"], {
            "mechanism": ["tidewheel-f"], "population": ["small-groups"],
            "assumption": ["asynchrony"], "outcome": ["latency"], "concept": [],
        })  # fmt: skip
        self.assertEqual(found["published_by"], "2024")
        self.assertEqual(found["unread"], ["cut", "networks"])

    def test_identifiers(self) -> None:
        found = read_question("Do RFC 791 and (arXiv:9912.00010v1) agree?", corpus().lexicon)
        self.assertEqual(
            found.identifiers, (Identifier("rfc", "791"), Identifier("arxiv", "9912.00010", 1))
        )
        self.assertReason("LITERATURE_QUESTION_UNREAD", read_question, "What is it?",
                          corpus().lexicon)  # fmt: skip

    def test_a_lexicon_cannot_be_ambiguous(self) -> None:
        document = load_file(FOLDER / "lexicon.json")
        document["terms"][1]["names"].append("Tidewheel")
        self.assertReason("LITERATURE_LEXICON_INVALID", Lexicon, document)

    def test_glossary_names_become_terms(self) -> None:
        terms = glossary_terms(SITE["_data/glossary.yml"], taken=["lease"])
        self.assertIn("quorum", {t["term"] for t in terms})
        self.assertNotIn("lease", {t["term"] for t in terms})
        lexicon = Lexicon({"schema_version": "1.0", "terms": terms})
        self.assertEqual([t.term for t in lexicon.read("a quorum")[0]], ["quorum"])


class Ranking(Case):
    def setUp(self) -> None:
        self.search = Search(corpus())

    def test_similarly_named_protocols_are_not_confused(self) -> None:
        plain = self.search.run("What does Tidewheel report?")
        fast = self.search.run("What does Tidewheel-F report?")
        self.assertIn(doi("tide"), works(plain))
        self.assertNotIn(doi("fast"), works(plain))
        self.assertIn(doi("fast"), works(fast))
        self.assertNotIn(doi("tide"), works(fast))

    def test_versions_of_one_work_share_a_row_and_keep_their_own_results(self) -> None:
        row = self.search.run("arXiv:9912.00010v1")["rows"][0]
        self.assertEqual([v["version"] for v in row["versions"]],
                         [doi("tide"), "arxiv:9912.00010v1"])  # fmt: skip
        self.assertEqual(
            {n["note_id"]: n["version"] for n in row["result"]},
            {"tide-result": doi("tide"), "early-result": "arxiv:9912.00010v1"},
        )

    def test_a_low_rank_does_not_hide_a_contradiction(self) -> None:
        result = self.search.run("Does Tidewheel lower latency in small groups?", limit=1)
        self.assertEqual(works(result), [doi("tide")])
        self.assertEqual(against(result), {"harbour-result": False})
        self.assertGreater(result["not_shown"], 0)
        self.assertEqual(result["rows"][0]["replication"], "not_replicated")

    def test_a_contradiction_appears_even_when_its_target_is_not_shown(self) -> None:
        result = self.search.run("Do lease reads keep linearizability under asynchrony?", limit=1)
        self.assertEqual(works(result), [doi("drift")])
        self.assertIn("drift-result", against(result))

    def test_a_correction_travels_with_the_corrected_work(self) -> None:
        row = self.search.run("10.5555/lit.fast")["rows"][0]
        self.assertEqual(row["notices"], [{"by": doi("fast.err"), "relation": "corrected_by",
                                           "version": doi("fast")}])  # fmt: skip
        self.assertIn("LITERATURE_NOTICE", row["gaps"])
        self.assertEqual([o["note"]["note_id"] for o in row["opposing"]], ["err-result"])

    def test_an_unavailable_copy_is_listed_without_invented_content(self) -> None:
        rows = {r["work"]: r for r in self.search.run(LATENCY)["rows"]}
        row = rows[doi("production")]
        self.assertLessEqual(
            {"LITERATURE_COPY_UNAVAILABLE", "LITERATURE_NOT_READ"}, set(row["gaps"])
        )
        self.assertEqual((row["result"], row["method"], row["interpretation"]), ([], [], []))
        self.assertIn("BIBLIOGRAPHY_ABSTRACT_MISSING", row["versions"][0]["questions"])

    def test_an_assumption_that_differs_is_said(self) -> None:
        rows = {
            r["work"]: r for r in self.search.run("Are lease reads safe with asynchrony?")["rows"]
        }
        self.assertEqual(rows[doi("lease")]["assumptions_that_differ"], ["synchrony"])
        self.assertIn("assumption differs", rows[doi("lease")]["relevance"])
        self.assertEqual(rows[doi("drift")]["assumptions_that_differ"], [])

    def test_a_machine_stance_is_only_a_proposal(self) -> None:
        row = self.search.run("Do overlapping quorums guarantee agreement?")["rows"][0]
        self.assertEqual([s["proposed"] for s in row["supporting"]], [True])

    def test_dates_and_what_is_not_covered(self) -> None:
        result = self.search.run("Tidewheel latency as of 2022")
        self.assertEqual(works(result)[0], doi("tide"))
        self.assertNotIn(doi("harbour"), works(result))
        # Later work that speaks against it still appears.
        self.assertIs(against(result)["harbour-result"], False)
        result = self.search.run("Does Tidewheel improve recovery in small groups? RFC 791")
        self.assertIn("rfc:791", result["uncovered"])

    def test_nothing_found(self) -> None:
        result = self.search.run("Which paper covers sharding?")
        self.assertEqual((result["rows"], result["against"]), ([], []))
        self.assertIn("LITERATURE_NOTHING_FOUND", result["codes"])


class Rights(Case):
    def test_withheld_material_is_announced_and_not_described(self) -> None:
        result = Search(corpus()).run("Does Tidewheel lose liveness?")
        text = json.dumps(result)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("sealed-result", text)
        self.assertLessEqual(
            {"RIGHTS_DENIED", "LITERATURE_OPPOSING_INCOMPLETE"}, set(result["codes"])
        )

    def test_local_permission_does_not_allow_a_hosted_result(self) -> None:
        result = Search(corpus(), hosted=True).run(LATENCY)
        self.assertFalse([n for row in result["rows"] for n in row["result"]])
        self.assertEqual({v["title"] for row in result["rows"] for v in row["versions"]}, {None})
        self.assertIn("RIGHTS_UNKNOWN", result["codes"])

    def test_a_changed_copy_invalidates_its_notes(self) -> None:
        folder = self.tempdir()
        write_tree(folder, files())
        document = json.loads((folder / "captures.json").read_bytes())
        document["holdings"][0]["source"]["digest"] = digest_bytes(b"another edition")
        (folder / "captures.json").write_text(json.dumps(document))
        self.assertReason("BIBLIOGRAPHY_ANNOTATION_UNSUPPORTED", corpus, folder)

    def test_a_stance_needs_known_notes(self) -> None:
        folder = self.tempdir()
        document = json.loads(files()["stances.json"])
        document["stances"][0]["target"] = "nothing"
        write_tree(folder, files() | {"stances.json": json.dumps(document).encode()})
        self.assertReason("LITERATURE_STANCE_INVALID", corpus, folder)


class Semantic:
    """Stands in for the retrieval area."""

    def __init__(self, *names: str) -> None:
        self.names = names

    def retrieve(self, task: Task, query: str, limit: int) -> RetrievalResult:
        place = Locator(1, 1, digest_bytes(b""))
        hits = [RetrievalHit(SourceRef.from_dict(source(name)), place, rank)
                for rank, name in enumerate(self.names, 1)]  # fmt: skip
        return RetrievalResult(tuple(hits), (), "fixture")


class Adapters(Case):
    def task(self) -> Task:
        return Task("t", "onconsensus", "reader", "read", "question", "q", AS_OF, (),
                    digest_bytes(b""), Budget(1, 1, 1, 1), ())  # fmt: skip

    def test_semantic_candidates_add_and_never_outrank_an_identifier(self) -> None:
        retriever = Semantic("cross", "elsewhere")
        self.assertIsInstance(retriever, Retriever)
        search = Search(corpus(), retriever=retriever, task=self.task())
        result = search.run("10.5555/lit.wait")
        self.assertEqual(works(result), [doi("wait"), doi("cross")])
        self.assertIn("LITERATURE_CANDIDATE_UNMAPPED", result["codes"])
        self.assertEqual(works(search.run("10.5555/lit.wait", mode="exact")), [doi("wait")])

    def test_a_recorded_order(self) -> None:
        material = corpus()
        found = works(Search(material).run(LATENCY, limit=20))

        def ranked(order: list[str], digest: str = material.digest) -> list[str]:
            document = {"schema_version": "1.0", "corpus_digest": digest,
                        "orders": [{"question": LATENCY, "works": order}]}  # fmt: skip
            search = Search(material, reranker=RecordedReranker(document, material.digest))
            return works(search.run(LATENCY, mode="reranked", limit=20))

        self.assertEqual(ranked(found[::-1]), found[::-1])
        for bad in (found[1:], [*found, doi("sign")], [*found, found[0]]):
            self.assertReason("LITERATURE_ORDER_INVALID", ranked, bad)
        self.assertReason("LITERATURE_ORDER_INVALID", ranked, found, digest_bytes(b"old corpus"))


class Measurement(Case):
    ARGS = (str(FOLDER), "--as-of", AS_OF, "--policy", str(FOLDER / "policy.json"))

    def test_twenty_development_questions(self) -> None:
        self.assertEqual(read_tree(FOLDER), files())
        code, result = run_cli("literature", "measure", *self.ARGS, str(FOLDER / "questions.json"))
        self.assertEqual((code, result["questions"]), (0, 20))
        shares = {
            m["mode"]: [(m[k]["count"], m[k]["total"]) for k in
                        ("recall_at_5", "citation_precision", "opposing_recall", "correctly_empty")]
            for m in result["modes"]
        }  # fmt: skip
        self.assertEqual(shares, MEASURED)

    def test_replay_and_exit_codes(self) -> None:
        one = run_cli("literature", "search", *self.ARGS, LATENCY)
        self.assertEqual(one, run_cli("literature", "search", *self.ARGS, LATENCY))
        self.assertEqual(one[0], 0)
        self.assertEqual(run_cli("literature", "search", *self.ARGS, "Any sharding?")[0], 4)

    def test_every_shown_text_is_a_note(self) -> None:
        result = Search(corpus()).run(LATENCY)
        for row in result["rows"]:
            for note in row["result"] + row["limitation"]:
                work, kind, text, section = NOTES[note["note_id"]]
                self.assertEqual((note["version"], note["text"]), (version(work), text))
                self.assertEqual(note["places"][0]["first"], section)


# (count, total) for recall@5, citation precision, opposing recall and correctly empty.
MEASURED = {
    "exact": [(16, 27), (18, 21), (11, 13), (2, 2)],
    "hybrid": [(27, 27), (30, 47), (13, 13), (2, 2)],
    "reranked": [(27, 27), (30, 47), (13, 13), (2, 2)],
}

if __name__ == "__main__":
    unittest.main()
