"""What is kept, what is reused, and that removed text is really gone."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest import mock

import oc_testing
from claims.graphs import AS_OF, REPOSITORY, T0, T1
from oc.core.canonical import digest_bytes, pretty
from oc.retrieval.store import Store
from retrieval.libraries import CANARY, CLOCK, LEASE, SECRET, Library, library
from retrieval.test_retrieval import Words

LATER = "2026-01-16T00:00:00Z"


def key(name: str) -> str:
    return digest_bytes(name.encode())


class AdmissionTests(oc_testing.Case):
    def test_a_refused_source_is_never_read(self) -> None:
        made = Library()
        read = mock.Mock()
        made.add("secret", SECRET, path="closed/secret.md", admit=False)
        codes = made.store.admit(
            made.ref("secret"), read, made.gate(), recorded_at=T0, purposes=["evaluation"]
        )
        self.assertEqual(codes, ("RIGHTS_DENIED",))
        read.assert_not_called()

    def test_each_kind_of_keeping_needs_permission(self) -> None:
        for action in ("store", "index"):
            made = Library()
            made.document["instruments"][0]["permits"].pop(action)
            self.assertEqual(made.add("lease", LEASE), ("RIGHTS_UNKNOWN",))
            self.assertEqual(list(made.store.all_documents()), [])

    def test_content_must_be_the_referenced_text(self) -> None:
        made = Library()
        made.add("lease", LEASE, admit=False)
        self.assertReason(
            "DIGEST_MISMATCH",
            made.store.admit,
            made.ref("lease"),
            lambda: b"other",
            made.gate(),
            recorded_at=T0,
            purposes=["evaluation"],
        )
        self.assertEqual(made.add("binary", b"\xff\x00"), ("RETRIEVAL_NOT_TEXT",))
        self.assertEqual(made.add("clock", CLOCK), ())
        self.assertEqual(made.add("clock", CLOCK), ("RETRIEVAL_ALREADY_INDEXED",))

    def test_partitions_by_sensitivity(self) -> None:
        directory = self.tempdir() / "store"
        made = Library(Store(directory))
        made.add("lease", LEASE)
        made.add("inner", SECRET, sensitivity="restricted", audience="editor")
        made.store.close()
        holding = [p.name for p in directory.iterdir() if CANARY.encode() in p.read_bytes()]
        self.assertEqual(holding, ["onconsensus.restricted.sqlite3"])
        self.assertEqual({p.stat().st_mode & 0o777 for p in directory.iterdir()}, {0o600})

    def test_derived_text_is_kept_with_its_most_sensitive_origin(self) -> None:
        directory = self.tempdir()
        made = library(Store(directory))
        made.add("inner", b"inner text", sensitivity="restricted", audience="editor")
        parents = [made.sources[name]["digest"] for name in ("inner", "lease")]
        made.store.put_derived(key("mix"), "note", CANARY, parents, made.rights.revision)
        made.store.put_derived(key("next"), "note", CANARY, [key("mix")], made.rights.revision)
        made.store.close()
        holding = [p.name for p in directory.iterdir() if CANARY.encode() in p.read_bytes()]
        self.assertEqual(holding, ["onconsensus.restricted.sqlite3"])

    def test_unsafe_or_damaged_places_are_refused(self) -> None:
        self.assertReason("RETRIEVAL_STORE_UNSAFE", Store, oc_testing.ROOT / "docs" / "store")
        directory = self.tempdir()
        (directory / "onconsensus.public.sqlite3").write_bytes(b"not a database" * 100)
        self.assertReason("RETRIEVAL_STORE_DAMAGED", Store, directory)


class CacheTests(oc_testing.Case):
    def test_cold_and_warm_answers_are_the_same(self) -> None:
        directory = self.tempdir()
        made = library(Store(directory))
        cold = made.retriever().find(made.task(), "lease drift", 5)
        with mock.patch("oc.retrieval.retriever.bm25", side_effect=AssertionError):
            warm = made.retriever().find(made.task(), "lease drift", 5)
        self.assertEqual(pretty(cold.to_dict()), pretty(warm.to_dict()))
        made.store.close()
        made.store = Store(directory)
        with mock.patch("oc.retrieval.retriever.bm25", side_effect=AssertionError):
            reopened = made.retriever().find(made.task(), "lease drift", 5)
        self.assertEqual(pretty(cold.to_dict()), pretty(reopened.to_dict()))

    def test_a_warm_cache_does_not_outlive_a_withdrawal(self) -> None:
        made = library()
        made.retriever().find(made.task(), "lease", 5)
        made.store.withdraw(made.sources["lease"]["digest"], "SYNTHETIC_REASON", AS_OF)
        found = made.retriever().find(made.task(), "lease", 5)
        self.assertEqual([h.source.source_id for h in found.result.hits], ["clock"])
        self.assertEqual(found.result.exclusion_codes, ("RETRIEVAL_WITHDRAWN",))
        self.assertEqual(made.add("lease", LEASE), ("RETRIEVAL_WITHDRAWN",))

    def test_a_warm_cache_does_not_outlive_a_policy(self) -> None:
        made = library()
        made.retriever().find(made.task(), "lease", 5)
        made.store.put_derived(
            key("answer"), "answer", "text", [made.sources["lease"]["digest"]], made.rights.revision
        )
        self.assertEqual(made.store.get_derived(key("answer"), made.gate()), "text")
        made.document["scopes"][0]["rules"][0]["instruments"] = ["closed"]
        self.assertIsNone(made.store.get_derived(key("answer"), made.gate()))
        found = made.retriever().find(made.task(), "lease", 5)
        self.assertEqual(found.result.hits, ())
        self.assertEqual(made.store.reconcile(made.gate())["documents"], 2)
        self.assertEqual(list(made.store.all_documents()), [])

    def test_vectors_go_when_embedding_is_no_longer_allowed(self) -> None:
        made, model = library(), Words()
        made.retriever(embedder=model).find(made.task(), "lease", 5)
        (document,) = made.store.versions(made.ref("lease"))
        (chunk,) = made.store.chunks(document)
        self.assertIsNotNone(made.store.vector(chunk, model.model_id))
        made.document["instruments"][0]["permits"]["embed"] = "DENY"
        made.store.reconcile(made.gate())
        self.assertIsNone(made.store.vector(chunk, model.model_id))
        self.assertEqual(made.store.text(chunk), LEASE.decode().rstrip())


class DerivedTests(oc_testing.Case):
    def derive(self, made: Library, name: str, *parents: str) -> None:
        made.store.put_derived(key(name), "note", name, parents, made.rights.revision)

    def test_withdrawal_reaches_everything_made_from_a_source(self) -> None:
        made = library()
        lease, clock = (made.sources[name]["digest"] for name in ("lease", "clock"))
        self.derive(made, "snippet", lease)
        self.derive(made, "summary", key("snippet"), clock)
        self.derive(made, "answer", key("summary"))
        self.derive(made, "unrelated", clock)
        record = made.store.withdraw(lease, "SYNTHETIC_REASON", AS_OF)
        self.assertEqual((record["documents"], record["derived"]), (1, 3))
        for name in ("snippet", "summary", "answer"):
            self.assertIsNone(made.store.get_derived(key(name), made.gate()))
        self.assertEqual(made.store.get_derived(key("unrelated"), made.gate()), "unrelated")
        again = made.store.withdraw(lease, "SYNTHETIC_REASON", AS_OF)
        self.assertEqual((again["documents"], again["derived"]), (0, 0))

    def test_origins_are_required(self) -> None:
        made = library()
        self.assertReason("EVIDENCE_MISSING", self.derive, made, "orphan")
        self.assertReason("UNKNOWN_SOURCE", self.derive, made, "orphan", key("unknown"))
        lease = made.sources["lease"]["digest"]
        self.derive(made, "a", lease)
        self.derive(made, "b", key("a"))
        self.assertReason("DUPLICATE_ID", self.derive, made, "a", key("b"))
        self.assertEqual(made.store.get_derived(key("a"), made.gate()), "a")

    def test_derived_text_is_as_sensitive_as_its_source(self) -> None:
        made = library()
        made.add("inner", SECRET, sensitivity="restricted", audience="editor")
        self.derive(made, "mix", made.sources["lease"]["digest"], made.sources["inner"]["digest"])
        self.derive(made, "next", key("mix"))
        self.assertIsNone(made.store.get_derived(key("next"), made.gate()))
        self.assertEqual(made.store.get_derived(key("next"), made.gate("editor")), "next")

    def test_correction(self) -> None:
        made = library()
        self.derive(made, "answer", made.sources["lease"]["digest"])
        old = made.ref("lease")
        made.add("fixed", LEASE.replace(b"before", b"well before"), path="open/lease.md")
        record = made.store.supersede(old, made.ref("fixed"), "2026-01-10T00:00:00Z")
        self.assertEqual(record["derived"], 1)
        find = made.retriever().find
        now = find(made.task(), "renews", 5)
        self.assertEqual([hit.source.source_id for hit in now.result.hits], ["fixed"])
        self.assertEqual(now.result.exclusion_codes, ("RETRIEVAL_SUPERSEDED",))
        then = find(made.task("lease", as_of="2026-01-05T00:00:00Z"), "renews", 5)
        self.assertEqual([hit.source.source_id for hit in then.result.hits], ["lease"])
        self.assertReason("UNKNOWN_SOURCE", made.store.supersede, old, old, T1)


class RemovalTests(oc_testing.Case):
    def files_holding(self, directory: Path, text: str) -> list[str]:
        return [p.name for p in directory.iterdir() if text.encode() in p.read_bytes()]

    def stored(self, **changes: Any) -> tuple[Path, Library]:
        directory = self.tempdir()
        made = library(Store(directory))
        made.add("canary", SECRET, **changes)
        made.retriever(embedder=Words()).find(made.task(), CANARY, 5)
        made.store.put_derived(
            key("answer"),
            "answer",
            f"about {CANARY}",
            [made.sources["canary"]["digest"]],
            made.rights.revision,
        )
        self.assertTrue(self.files_holding(directory, CANARY))
        return directory, made

    def test_withdrawn_text_leaves_the_files(self) -> None:
        directory, made = self.stored()
        made.store.withdraw(made.sources["canary"]["digest"], "SYNTHETIC_REASON", AS_OF)
        self.assertEqual(self.files_holding(directory, CANARY), [])
        self.assertEqual(self.files_holding(directory, "open/canary.md"), [])

    def test_an_interrupted_withdrawal_is_finished_on_opening(self) -> None:
        directory, made = self.stored()
        digest = made.sources["canary"]["digest"]
        with (
            mock.patch.object(Store, "_purge", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            made.store.withdraw(digest, "SYNTHETIC_REASON", AS_OF)
        # Unusable at once, before anything was removed.
        self.assertTrue(self.files_holding(directory, CANARY))
        self.assertIsNone(made.store.get_derived(key("answer"), made.gate()))
        found = made.retriever().find(made.task(), CANARY, 5)
        self.assertEqual(found.result.hits, ())
        made.store.close()
        made.store = Store(directory)
        self.assertEqual(self.files_holding(directory, CANARY), [])

    def test_a_restored_old_copy_is_purged_again(self) -> None:
        directory, made = self.stored()
        file = directory / "onconsensus.public.sqlite3"
        backup = file.read_bytes()
        made.store.withdraw(made.sources["canary"]["digest"], "SYNTHETIC_REASON", AS_OF)
        made.store.close()
        file.write_bytes(backup)
        Store(directory).close()
        self.assertEqual(self.files_holding(directory, CANARY), [])

    def test_the_same_bytes_elsewhere_go_too(self) -> None:
        made = library()
        made.add("copy", LEASE, path="open/copy.md")
        record = made.store.withdraw(made.sources["lease"]["digest"], "SYNTHETIC_REASON", LATER)
        self.assertEqual(record["documents"], 2)
        self.assertEqual({d.source.repository for d in made.store.all_documents()}, {REPOSITORY})
