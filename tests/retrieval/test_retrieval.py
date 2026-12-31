"""What a task may find, in which order, and what it learns about the rest."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any
from unittest import mock

import oc_testing
from claims.graphs import AS_OF, FAR, REPOSITORY, REVISION, T1
from oc.claims.graph import ClaimLog
from oc.core.canonical import digest_bytes, pretty
from oc.core.interfaces import Edge, IndexedFile, Retriever
from oc.core.schema import validate
from oc.retrieval.counterevidence import RecordedCounterEvidence
from oc.retrieval.retriever import Found
from oc.retrieval.store import Store
from retrieval.libraries import (
    CANARY,
    CLOCK,
    LEASE,
    SECRET,
    Library,
    committed,
    disputed,
    library,
    source,
)
from review.ledgers import Ledger


def ids(found: Found) -> list[str]:
    return [hit.source.source_id for hit in found.result.hits]


def codes(found: Found) -> list[str]:
    return list(found.result.exclusion_codes)


class Words:
    """A synthetic local model: one dimension for each word it knows."""

    model_id = "synthetic-words-v1"
    hosted = False
    minimum = 0.5
    known = ("lease", "drift", "renews", "skew")

    def __init__(self) -> None:
        self.seen: list[str] = []

    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        self.seen += texts
        # "skew" means "drift" to this model.
        texts = [text.lower().replace("skew", "drift") for text in texts]
        return [[float(text.count(word)) for word in self.known] for text in texts]


class Backwards:
    model_id = "synthetic-backwards-v1"
    hosted = False

    def rerank(self, query: str, texts: Sequence[str]) -> Sequence[int]:
        return list(reversed(range(len(texts))))


class Index:
    """A synthetic exact-revision index, as #4 provides."""

    revision = REVISION

    def __init__(self, files: dict[str, bytes]) -> None:
        self._files = files

    def files(self) -> Sequence[IndexedFile]:
        return [IndexedFile(path, "git:synthetic", "file") for path in self._files]

    def edges(self) -> Sequence[Edge]:
        return []

    def read(self, path: str) -> bytes:
        return self._files[path]


class Events:
    def __init__(self) -> None:
        self.events: list[Mapping[str, Any]] = []

    def record(self, event: Mapping[str, Any]) -> None:
        self.events.append(event)


class FindingTests(oc_testing.Case):
    def test_finds_text_and_returns_places_only(self) -> None:
        made = library()
        self.assertIsInstance(made.retriever(), Retriever)
        found = made.retriever().find(made.task(), "leader quorum", 5)
        self.assertEqual(ids(found), ["lease"])
        validate(found.to_dict(), "v1/retrieval/response.schema.json")
        self.assertNotIn("renews", pretty(found.to_dict()))
        texts = made.retriever().texts(made.task(), found.result.hits)
        self.assertEqual(texts, (LEASE.decode().rstrip(),))
        self.assertEqual(digest_bytes(texts[0].encode()), found.result.hits[0].locator.span_digest)
        self.assertEqual(found.receipt("0").status.value, "ANSWERED")

    def test_long_sources_are_returned_as_line_ranges(self) -> None:
        made = Library()
        lines = [f"line {number}" for number in range(1, 46)]
        lines[29] = "the needle"
        made.add("long", "\n".join(lines).encode())
        (hit,) = made.retriever().find(made.task(), "needle", 5).result.hits
        self.assertEqual((hit.locator.start_line, hit.locator.end_line), (21, 40))

    def test_exact_names_come_first(self) -> None:
        made = library()
        made.add("notes", b"# Unrelated\n")
        digest = made.sources["notes"]["digest"]
        for query in ("open/notes.md lease", "notes.md lease", "notes lease", f"{digest} lease"):
            found = made.retriever().find(made.task(), query, 5)
            self.assertEqual(ids(found)[0], "notes", query)
            self.assertEqual(found.methods[0], ("exact",))
            self.assertIn("lease", ids(found))

    def test_a_newer_unauthorized_near_match_never_displaces_an_exact_record(self) -> None:
        made = library()
        before = made.retriever().find(made.task("lease", "clock"), "open/lease.md quorum", 1)
        refused = made.add("secret", SECRET, recorded_at=T1, path="closed/lease.md")
        self.assertEqual(refused, ("RIGHTS_DENIED",))
        after = made.retriever().find(made.task(), "open/lease.md quorum", 1)
        self.assertEqual(ids(after), ["lease"])
        self.assertEqual(after.result.hits, before.result.hits)
        self.assertEqual(codes(after), ["RIGHTS_DENIED"])

    def test_query_and_limit_are_bounded(self) -> None:
        made = library()
        for query, limit in (("", 5), (" ", 5), ("x" * 2001, 5), ("lease", 0), ("lease", 101)):
            self.assertReason(
                "RETRIEVAL_QUERY_INVALID", made.retriever().find, made.task(), query, limit
            )

    def test_search_syntax_is_only_text(self) -> None:
        made = library()
        for query in ('"', "lease OR", "NEAR(", "body:lease*", "'; DROP TABLE documents; --"):
            made.retriever().find(made.task(), query, 5)
        self.assertEqual(ids(made.retriever().find(made.task(), "renews", 5)), ["lease"])

    def test_the_task_must_ask_for_the_tool_and_pay_for_it(self) -> None:
        made = library()
        find = made.retriever().find
        task = made.task(requested_tools=["claim.explain"])
        self.assertReason("TOOL_NOT_REQUESTED", find, task, "lease", 5)
        budget = made.task_document()["budget"] | {"max_tool_calls": 0}
        self.assertReason("BUDGET_EXCEEDED", find, made.task(budget=budget), "lease", 5)


class FilterTests(oc_testing.Case):
    def only(self, made: Library, **task: Any) -> list[str]:
        found = made.retriever().find(made.task(**task), "lease leader quorum", 5)
        self.assertEqual(ids(found), [])
        self.assertNotEqual(found.receipt("0").status.value, "ANSWERED")
        return codes(found)

    def test_rights(self) -> None:
        made = Library()
        made.add("secret", SECRET, path="closed/lease.md")
        made.add("other", SECRET, path="elsewhere/lease.md")
        self.assertEqual(self.only(made), ["RIGHTS_DENIED", "RIGHTS_UNKNOWN"])
        made = Library()
        made.add("lease", LEASE, admit=False)
        self.assertEqual(self.only(made), ["RETRIEVAL_NOT_INDEXED"])
        # Permission that ends after a source was indexed ends its use too.
        made = library()
        made.document["scopes"][0]["rules"][0]["instruments"] = ["closed"]
        self.assertEqual(self.only(made), ["RIGHTS_DENIED"])
        found = made.retriever().find(made.task(), "lease", 5)
        self.assertEqual(found.receipt("0").status.value, "DENIED")

    def test_a_revision_the_policy_does_not_cover(self) -> None:
        made = library()
        made.document["scopes"][0]["revisions"] = ["fixture:other"]
        self.assertEqual(self.only(made), ["RIGHTS_UNKNOWN"])

    def test_policy_revision(self) -> None:
        made = library()
        task = made.task(policy_revision="sha256:" + "0" * 64)
        found = made.retriever().find(task, "lease", 5)
        self.assertEqual((ids(found), codes(found)), ([], ["POLICY_REVISION_MISMATCH"]))

    def test_audience_cannot_be_widened_by_the_task(self) -> None:
        made = Library()
        self.assertEqual(made.add("inner", LEASE, sensitivity="restricted", audience="editor"), ())
        made.sources["inner"]["sensitivity"] = "public"  # the task says otherwise
        self.assertEqual(self.only(made), ["RIGHTS_DENIED"])
        found = made.retriever().find(made.task(actor_role="editor"), "lease", 5)
        self.assertEqual(found.result.hits[0].source.sensitivity, "restricted")

    def test_purpose_and_time(self) -> None:
        self.assertEqual(self.only(library(), purpose="evaluation"), ["RETRIEVAL_PURPOSE"])
        made = Library()
        made.add("later", LEASE, recorded_at="2026-02-01T00:00:00Z")
        self.assertEqual(self.only(made), ["RETRIEVAL_NOT_YET_RECORDED"])

    def test_stale_revision_is_named_only_to_those_who_may_read_it(self) -> None:
        made = library()
        del made.sources["clock"]
        made.sources["lease"]["revision"] = "fixture:older"
        self.assertEqual(self.only(made), ["RETRIEVAL_REVISION_STALE"])
        inner = Library()
        inner.add("inner", LEASE, sensitivity="restricted", audience="editor")
        inner.sources["inner"]["revision"] = "fixture:older"
        with_it = self.only(inner)
        inner.store = Store()
        self.assertEqual((with_it, self.only(inner)), (["RIGHTS_DENIED"], ["RIGHTS_DENIED"]))

    def test_changed_content_is_another_source(self) -> None:
        made = library()
        del made.sources["clock"]
        made.sources["lease"]["digest"] = digest_bytes(b"changed")
        self.assertEqual(self.only(made), ["RETRIEVAL_REVISION_STALE"])

    def test_the_repository_index_confirms_an_exact_name(self) -> None:
        made = library()
        good = {REPOSITORY: Index({"open/lease.md": LEASE, "open/clock.md": CLOCK})}
        found = made.retriever(indexes=good).find(made.task(), "open/lease.md", 5)
        self.assertEqual(ids(found)[0], "lease")
        for files in ({"open/lease.md": b"changed"}, {}):
            bad = {REPOSITORY: Index(files)}
            found = made.retriever(indexes=bad).find(made.task("lease"), "open/lease.md", 5)
            self.assertEqual(ids(found), [])
            self.assertIn("EVIDENCE_STALE", codes(found))


class LeakTests(oc_testing.Case):
    def test_an_unlisted_source_changes_nothing(self) -> None:
        """Not its presence, and not its words in the statistics."""
        quiet, busy = library(), library()
        for number in range(8):
            busy.add(
                f"inner-{number}",
                SECRET + str(number).encode(),
                sensitivity="restricted",
                audience="editor",
            )
        for query in ("lease quorum", "drift", CANARY):
            outputs = {
                pretty(m.retriever().find(m.task("lease", "clock"), query, 5).to_dict())
                for m in (quiet, busy)
            }
            self.assertEqual(len(outputs), 1, query)

    def test_a_refused_source_does_not_influence_the_results(self) -> None:
        quiet, busy = library(), library()
        busy.add("inner", SECRET, sensitivity="restricted", audience="editor")
        first = quiet.retriever().find(quiet.task(), "lease", 5)
        second = busy.retriever().find(busy.task(), "lease", 5)
        self.assertEqual(first.result.hits, second.result.hits)
        self.assertEqual(first.result.generation, second.result.generation)
        self.assertEqual(codes(second), ["RIGHTS_DENIED"])
        events = Events()
        found = busy.retriever(events=events).find(busy.task(), CANARY, 5)
        for output in (found.to_dict(), found.receipt("0").to_dict(), events.events):
            text = pretty(output)
            self.assertNotIn(CANARY, text)
            self.assertNotIn("inner", text)
            self.assertNotIn(busy.sources["inner"]["digest"], text)

    def test_hidden_words_do_not_change_the_order(self) -> None:
        """If hidden text counted, "alpha" would look common and `one` would drop."""
        made = Library()
        made.add("one", b"alpha here")
        made.add("two", b"beta here")
        for number in range(6):
            data = f"alpha {number}".encode()
            made.add(f"inner-{number}", data, sensitivity="restricted", audience="editor")
        find = made.retriever().find
        self.assertEqual(ids(find(made.task(), "alpha beta", 5)), ["one", "two"])
        everything = find(made.task(actor_role="editor"), "alpha beta", 9)
        self.assertEqual(ids(everything)[0], "two")

    def test_projects_are_separate(self) -> None:
        made = Library()
        foreign = source("foreign", SECRET, project="axiom")
        self.assertReason("PROJECT_MISMATCH", made.add, "foreign", SECRET, project="axiom")
        self.assertReason("PROJECT_MISMATCH", made.task, source_refs=[foreign])
        self.assertEqual(list(made.store.all_documents()), [])
        # The same guard at the store, for a second valid project.
        with mock.patch("oc.core.contracts.PROJECTS", frozenset({"onconsensus", "second"})):
            task = made.task(
                project="second", source_refs=[source("foreign", SECRET, project="second")]
            )
            self.assertReason("PROJECT_MISMATCH", made.retriever().find, task, "lease", 5)

    def test_text_is_checked_again_before_release(self) -> None:
        made = library()
        found = made.retriever().find(made.task(), "leader", 5)
        hits = found.result.hits
        self.assertReason("RIGHTS_UNKNOWN", made.retriever().texts, made.task(), hits, hosted=True)
        self.assertReason("RIGHTS_DENIED", made.retriever().texts, made.task("clock"), hits)
        made.store.withdraw(made.sources["lease"]["digest"], "SYNTHETIC_REASON", AS_OF)
        self.assertReason("RIGHTS_DENIED", made.retriever().texts, made.task(), hits)

    def test_a_withdrawal_during_a_search_stops_the_answer(self) -> None:
        made = library()

        class Slow(Backwards):
            def rerank(self, query: str, texts: Sequence[str]) -> Sequence[int]:
                made.store.withdraw(made.sources["clock"]["digest"], "SYNTHETIC_REASON", AS_OF)
                return super().rerank(query, texts)

        find = made.retriever(reranker=Slow()).find
        self.assertReason("EVIDENCE_STALE", find, made.task("lease", "clock"), "leader", 5)

    def test_events_carry_digests_and_codes(self) -> None:
        made, events = library(), Events()
        made.retriever(events=events).find(made.task(), "leader", 5)
        text = json.dumps(events.events)
        for private in ("leader", "open/lease.md", '"lease"'):
            self.assertNotIn(private, text)


class ModelTests(oc_testing.Case):
    def test_vectors_are_fused_with_words(self) -> None:
        made, model = library(), Words()
        self.assertEqual(ids(made.retriever().find(made.task(), "skew", 5)), [])
        found = made.retriever(embedder=model).find(made.task(), "skew", 5)
        self.assertEqual((ids(found), found.methods), (["clock"], (("vector",),)))

    def test_only_text_that_may_be_embedded_reaches_the_model(self) -> None:
        made, model = library(), Words()
        made.document["instruments"][0]["permits"]["embed"] = "DENY"
        found = made.retriever(embedder=model).find(made.task(), "lease", 5)
        self.assertEqual(sorted(ids(found)), ["clock", "lease"])
        self.assertEqual(model.seen, [])

    def test_an_unavailable_vector_service_leaves_word_search(self) -> None:
        class Down(Words):
            def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
                raise ConnectionError("synthetic outage")

        class Broken(Words):
            def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
                return [[float("nan")]] * len(texts)

        made = library()
        plain = made.retriever().find(made.task(), "leader", 5)
        for model in (Down(), Broken()):
            found = made.retriever(embedder=model).find(made.task(), "leader", 5)
            self.assertEqual(found.result.hits, plain.result.hits)
            self.assertEqual(codes(found), ["RETRIEVAL_VECTOR_UNAVAILABLE"])
        # The reduced answer was not kept: the same model ID now works.
        found = made.retriever(embedder=Words()).find(made.task(), "leader", 5)
        self.assertEqual(codes(found), [])

    def test_a_reranker_may_only_reorder(self) -> None:
        made = library()
        usual = ids(made.retriever().find(made.task(), "drift leader", 5))
        found = made.retriever(reranker=Backwards()).find(made.task(), "drift leader", 5)
        self.assertEqual(ids(found), usual[::-1])

        class Inventive(Backwards):
            model_id = "synthetic-inventive-v1"

            def rerank(self, query: str, texts: Sequence[str]) -> Sequence[int]:
                return [0, 0]

        found = made.retriever(reranker=Inventive()).find(made.task(), "drift leader", 5)
        self.assertEqual((ids(found), codes(found)), (usual, ["RETRIEVAL_RERANK_UNAVAILABLE"]))

    def test_hosted_models_are_refused(self) -> None:
        for role, model in (("embedder", Words()), ("reranker", Backwards())):
            model.hosted = True
            self.assertReason("RETRIEVAL_HOSTED_REFUSED", library().retriever, **{role: model})


class CounterEvidenceTests(oc_testing.Case):
    def test_contradictions_are_shown_past_the_limit(self) -> None:
        made = library()
        claims = RecordedCounterEvidence(ClaimLog(disputed(made).document))
        found = made.retriever(claims=claims).find(made.task(), "leader", 1)
        self.assertEqual(ids(found), ["lease", "clock"])
        self.assertEqual(found.roles, ("result", "counterevidence"))
        self.assertEqual(found.receipt("0").status.value, "ANSWERED")

    def test_a_contradiction_that_cannot_be_shown_prevents_an_answer(self) -> None:
        made = library()
        claims = RecordedCounterEvidence(ClaimLog(disputed(made).document))
        found = made.retriever(claims=claims).find(made.task("lease"), "leader", 5)
        self.assertEqual(codes(found), ["RETRIEVAL_COUNTEREVIDENCE_INCOMPLETE"])
        self.assertNotIn("clock", pretty(found.to_dict()))
        receipt = found.receipt("0")
        self.assertEqual(receipt.status.value, "NO_DECISION")
        self.assertEqual(receipt.decisions[0].outcome.value, "UNKNOWN")

    def test_a_contradiction_counts_only_once_it_is_known(self) -> None:
        made = library()
        claims = RecordedCounterEvidence(ClaimLog(disputed(made).document))
        task = made.task("lease", as_of="2026-01-01T12:00:00Z")
        self.assertEqual(codes(made.retriever(claims=claims).find(task, "leader", 5)), [])


class NoDecisionTests(oc_testing.Case):
    def test_nothing_found_is_a_structured_answer(self) -> None:
        made = library()
        found = made.retriever().find(made.task(), "nonexistentword", 5)
        receipt = found.receipt("0").to_dict()
        validate(receipt, "v1/core/receipt.schema.json")
        self.assertEqual(receipt["status"], "NO_DECISION")
        self.assertEqual(receipt["assertions"], [])
        self.assertEqual(
            receipt["decisions"][0]["reason_codes"], ["EVIDENCE_MISSING", "RETRIEVAL_NO_MATCH"]
        )
        self.assertEqual(receipt["next_human_action"]["action"], "SUPPLY_EVIDENCE")

    def test_expired_policy(self) -> None:
        made = library()
        made.document["valid_until"] = FAR
        found = made.retriever().find(made.task(as_of="2026-08-01T00:00:00Z"), "lease", 5)
        self.assertEqual(codes(found), ["RIGHTS_UNKNOWN"])
        self.assertEqual(found.receipt("0").status.value, "NO_DECISION")


class CommandTests(oc_testing.Case):
    root = oc_testing.FIXTURES / "retrieval"

    def test_fixtures_match_their_builder(self) -> None:
        for name, files in committed().items():
            self.assertEqual(oc_testing.read_tree(self.root / name), files)

    def test_answer_and_replay(self) -> None:
        argv = ("retrieve", str(self.root / "answered"), "--query", "leader quorum", "--limit", "1")
        code, output = oc_testing.run_cli(*argv)
        self.assertEqual(code, 0)
        roles = [(hit["source"]["source_id"], hit["role"]) for hit in output["response"]["hits"]]
        self.assertEqual(roles, [("lease", "result"), ("clock", "counterevidence")])
        self.assertEqual(oc_testing.run_cli(*argv), (code, output))

    def test_stale_bundle_gives_no_decision(self) -> None:
        code, output = oc_testing.run_cli("retrieve", str(self.root / "stale"), "--query", "lease")
        self.assertEqual(code, 4)
        self.assertEqual(output["response"]["hits"], [])
        self.assertEqual(output["receipt"]["status"], "NO_DECISION")

    def test_reviews_are_needed(self) -> None:
        """Without the owner's confirmed reading of the terms, nothing is permitted."""
        bundle = self.tempdir()
        files = committed()["answered"]
        oc_testing.write_tree(bundle, files)
        (bundle / "reviews.json").write_text(pretty(Ledger().document))
        code, output = oc_testing.run_cli("retrieve", str(bundle), "--query", "lease")
        self.assertEqual((code, output["response"]["hits"]), (4, []))
