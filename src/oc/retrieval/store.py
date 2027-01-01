"""Local storage, split by project and sensitivity.

Each partition is its own SQLite file. A small control file holds withdrawals.
A withdrawal is committed there first and then removed from every partition, so
an interruption leaves data that is already unusable and is purged on opening.
"""

from __future__ import annotations

import json
import re
import sqlite3
import struct
import unicodedata
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from weakref import finalize

from oc.core.canonical import canonical_bytes, digest_bytes, digest_object
from oc.core.contracts import PROJECTS, Locator, SourceRef, parse_time
from oc.core.errors import OcError, Reason
from oc.core.interfaces import Action
from oc.core.paths import line_span
from oc.retrieval.gate import Gate
from oc.retrieval.metadata import Metadata
from oc.retrieval.reasons import RetrievalReason as R
from oc.retrieval.segments import scientific_segments
from oc.rights.lineage import descendants
from oc.rights.private import private_directory

SENSITIVITIES = ("public", "internal", "restricted")
CHUNK_LINES = 20
_EMPTY_METADATA = Metadata()
_TOKEN = re.compile(r"[^\W_]+")

_PARTITION = """
CREATE TABLE IF NOT EXISTS documents (
  key TEXT PRIMARY KEY, digest TEXT NOT NULL, place TEXT NOT NULL, source TEXT NOT NULL,
  recorded_at TEXT NOT NULL, purposes TEXT NOT NULL, superseded_at TEXT,
  metadata TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY, document TEXT NOT NULL REFERENCES documents(key),
  start_line INTEGER NOT NULL, end_line INTEGER NOT NULL, span_digest TEXT NOT NULL,
  tokens INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS chunks_document ON chunks(document);
CREATE VIRTUAL TABLE IF NOT EXISTS content USING fts5(
  body, tokenize = "unicode61 remove_diacritics 0");
CREATE VIRTUAL TABLE IF NOT EXISTS normalized_content USING fts5(
  body, tokenize = "ascii");
CREATE TABLE IF NOT EXISTS vectors (
  chunk INTEGER NOT NULL, model TEXT NOT NULL, vector BLOB NOT NULL,
  policy TEXT, decision TEXT, PRIMARY KEY (chunk, model));
CREATE TABLE IF NOT EXISTS derived (
  key TEXT PRIMARY KEY, kind TEXT NOT NULL, policy TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS parents (
  child TEXT NOT NULL, parent TEXT NOT NULL, PRIMARY KEY (child, parent));
"""
_CONTROL = """
CREATE TABLE IF NOT EXISTS withdrawals (
  digest TEXT PRIMARY KEY, reason_code TEXT NOT NULL, at TEXT NOT NULL,
  purged INTEGER NOT NULL DEFAULT 0);
"""


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(unicodedata.normalize("NFKC", text).casefold())


def _fts_tokens(words: Iterable[str]) -> str:
    # ASCII encoding makes SQLite and Python agree on every Unicode token boundary.
    return " ".join(word.encode().hex() for word in words)


@dataclass(frozen=True, slots=True)
class Document:
    """An admitted source. `source` is as it was admitted, not as a task describes it."""

    key: str
    source: SourceRef
    recorded_at: str
    purposes: frozenset[str]
    superseded_at: str | None
    metadata: Metadata


@dataclass(frozen=True, slots=True)
class Chunk:
    partition: str
    id: int
    locator: Locator
    tokens: int
    document: str
    source_digest: str


def _place(source: SourceRef) -> str:
    """Where a source is, whatever its revision."""
    return digest_object("retrieval.place", [source.project, source.repository, source.path])


def document_key(source: SourceRef) -> str:
    """An exact source. A task's own label and declared sensitivity are not part of it."""
    return digest_object(
        "retrieval.document",
        [source.project, source.repository, source.revision, source.path, source.digest],
    )


class Store:
    """All partitions of one project. `directory` None keeps everything in memory."""

    def __init__(
        self,
        directory: Path | None = None,
        project: str = "onconsensus",
        *,
        structured_segments: bool = False,
    ) -> None:
        if project not in PROJECTS:
            raise OcError(Reason.PROJECT_MISMATCH, "unknown project")
        if structured_segments and directory is not None:
            raise OcError(
                R.RETRIEVAL_STORE_UNSAFE, "structured segmentation requires a fresh index"
            )
        self._segment = scientific_segments if structured_segments else _chunks
        self.project = project
        self._directory = (
            private_directory(directory, R.RETRIEVAL_STORE_UNSAFE) if directory else None
        )
        if self._directory is not None and self._directory.stat().st_mode & 0o077:
            raise OcError(R.RETRIEVAL_STORE_UNSAFE, "the store directory is not private")
        opened: list[sqlite3.Connection] = []
        self._closing = finalize(self, _close, opened)
        self._control = self._open("control", _CONTROL, opened)
        self._partitions = {name: self._open(name, _PARTITION, opened) for name in SENSITIVITIES}
        for connection in self._partitions.values():
            self._upgrade(connection)
        # Finish what an interruption, or a restored older copy, left behind.
        rows = self._control.execute("SELECT digest, purged FROM withdrawals ORDER BY digest")
        found = [digest for digest, purged in rows if not purged or self._present(digest)]
        if found:
            self._purge(found)
            self._mark_purged(found)

    def _open(self, name: str, schema: str, opened: list[sqlite3.Connection]) -> sqlite3.Connection:
        path = ":memory:"
        if self._directory is not None:
            file = self._directory / f"{self.project}.{name}.sqlite3"
            if file.is_symlink() or (
                file.exists() and (not file.is_file() or file.stat().st_nlink != 1)
            ):
                self.close()
                raise OcError(R.RETRIEVAL_STORE_UNSAFE, "a partition is not a private file")
            file.touch(mode=0o600)
            file.chmod(0o600)
            path = str(file)
        connection = sqlite3.connect(path, isolation_level=None)
        opened.append(connection)
        try:
            connection.execute("PRAGMA secure_delete = ON")
            connection.execute("PRAGMA temp_store = MEMORY")
            connection.execute("PRAGMA journal_mode = DELETE")
            connection.executescript(schema)
        except sqlite3.DatabaseError:
            self.close()
            raise OcError(R.RETRIEVAL_STORE_DAMAGED, "a partition cannot be read") from None
        return connection

    def _upgrade(self, connection: sqlite3.Connection) -> None:
        """Upgrade old partitions without reading their content."""
        with self._writing(connection):
            for table, name, declaration in (
                ("documents", "metadata", "TEXT NOT NULL DEFAULT '{}'"),
                ("vectors", "policy", "TEXT"),
                ("vectors", "decision", "TEXT"),
            ):
                cols = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                if name not in cols:
                    connection.execute(  # noqa: S608 - declarations above are constants
                        f"ALTER TABLE {table} ADD COLUMN {name} {declaration}"
                    )

    def close(self) -> None:
        """Also happens by itself once the store is no longer referenced."""
        self._closing()

    @contextmanager
    def _writing(self, connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield connection
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")

    # Admission -------------------------------------------------------------

    def admit(
        self,
        source: SourceRef,
        read: Callable[[], bytes],
        gate: Gate,
        *,
        recorded_at: str,
        purposes: Collection[str],
        metadata: Metadata = _EMPTY_METADATA,
    ) -> tuple[str, ...]:
        """Index the permitted lines of a source. Empty means all of them.

        `read` is called only after the policy allows acquiring the source. The
        codes say why something was left out.
        """
        parse_time(recorded_at)
        if source.project != self.project:
            raise OcError(Reason.PROJECT_MISMATCH, "the source belongs to another project")
        if self.withdrawn(source.digest):
            return (R.RETRIEVAL_WITHDRAWN.value,)
        refusal = gate.check(source, None, Action.ACQUIRE).refusal
        if refusal is not None:
            return (refusal.value,)
        if metadata != _EMPTY_METADATA and any(
            gate.check(source, None, action).refusal is not None
            for action in (Action.STORE, Action.INDEX, Action.RETRIEVE_LOCAL)
        ):
            metadata = _EMPTY_METADATA
        previous = self.document(source)
        if previous is not None:
            if (
                previous.metadata != metadata
                or previous.purposes != frozenset(purposes)
                or previous.recorded_at != recorded_at
                or previous.source.kind != source.kind
                or previous.source.sensitivity != source.sensitivity
            ):
                raise OcError(R.RETRIEVAL_CATALOG_CONFLICT, "stored catalog entry has changed")
            return (R.RETRIEVAL_ALREADY_INDEXED.value,)
        data = read()
        if digest_bytes(data) != source.digest:
            raise OcError(Reason.DIGEST_MISMATCH, "content differs from the reference")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return (R.RETRIEVAL_NOT_TEXT.value,)

        codes: set[str] = set()
        kept: list[tuple[Locator, str]] = []
        for locator, text in self._segment(data):
            refusals = {
                gate.check(source, locator, action).refusal
                for action in (Action.STORE, Action.INDEX)
            } - {None}
            if refusals:
                codes.update(refusal.value for refusal in refusals if refusal)
            else:
                kept.append((locator, text))
        if kept:
            key = document_key(source)
            with self._writing(self._partitions[source.sensitivity]) as connection:
                connection.execute(
                    "INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?, NULL, ?)",
                    (
                        key,
                        source.digest,
                        _place(source),
                        canonical_bytes(source.to_dict()).decode(),
                        recorded_at,
                        json.dumps(sorted(purposes)),
                        canonical_bytes(metadata.to_dict()).decode(),
                    ),
                )
                for locator, text in kept:
                    cursor = connection.execute(
                        "INSERT INTO chunks (document, start_line, end_line, span_digest, tokens)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (
                            key,
                            locator.start_line,
                            locator.end_line,
                            locator.span_digest,
                            len(tokens(text)),
                        ),
                    )
                    connection.execute(
                        "INSERT INTO content (rowid, body) VALUES (?, ?)", (cursor.lastrowid, text)
                    )
                    connection.execute(
                        "INSERT INTO normalized_content (rowid, body) VALUES (?, ?)",
                        (cursor.lastrowid, _fts_tokens(tokens(text))),
                    )
        return tuple(sorted(codes))

    # Reading. Callers check rights first. ----------------------------------

    def document(self, source: SourceRef) -> Document | None:
        """The exact source, in whichever partition it was admitted to."""
        return next(self._documents("key", document_key(source)), None)

    def versions(self, source: SourceRef) -> Iterator[Document]:
        """Every admitted version of the file at this place."""
        return self._documents("place", _place(source))

    def with_digest(self, digest: str) -> Iterator[Document]:
        return self._documents("digest", digest)

    def all_documents(self) -> Iterator[Document]:
        return self._documents(None, "")

    def _documents(self, column: str | None, value: str) -> Iterator[Document]:
        where, values = (f" WHERE {column} = ?", (value,)) if column else ("", ())
        for connection in self._partitions.values():
            rows = connection.execute(
                "SELECT key, source, recorded_at, purposes, superseded_at, metadata"  # noqa: S608 - fixed columns
                f" FROM documents{where} ORDER BY key",
                values,
            ).fetchall()
            for key, source, recorded_at, purposes, superseded_at, metadata in rows:
                yield Document(
                    key,
                    SourceRef.from_dict(json.loads(source)),
                    recorded_at,
                    frozenset(json.loads(purposes)),
                    superseded_at,
                    Metadata.from_dict(json.loads(metadata)),
                )

    def chunks(self, document: Document) -> list[Chunk]:
        partition = document.source.sensitivity
        rows = self._partitions[partition].execute(
            "SELECT id, start_line, end_line, span_digest, tokens FROM chunks"
            " WHERE document = ? ORDER BY start_line",
            (document.key,),
        )
        return [
            Chunk(
                partition,
                chunk,
                Locator(first, last, digest),
                count,
                document.key,
                document.source.digest,
            )
            for chunk, first, last, digest, count in rows
        ]

    def matching(self, chunks: Collection[Chunk], terms: Sequence[str]) -> set[Chunk]:
        """Run MATCH only for IDs in the already-authorized candidate set."""
        if not terms:
            return set()
        query = " OR ".join(_fts_tokens(sorted(set(terms))).split())
        found: set[Chunk] = set()
        for chunk in chunks:
            if self.withdrawn(chunk.source_digest):
                continue
            connection = self._partitions[chunk.partition]
            # Pre-upgrade chunks are searched using the same tokenizer. They
            # are read by exact allowed row, and are not rewritten on a read.
            if (
                connection.execute(
                    "SELECT 1 FROM normalized_content WHERE rowid = ?", (chunk.id,)
                ).fetchone()
                is None
            ):
                if set(terms).intersection(tokens(self.text(chunk))):
                    found.add(chunk)
            elif connection.execute(
                "SELECT 1 FROM normalized_content"
                " JOIN chunks ON chunks.id = normalized_content.rowid"
                " WHERE chunks.id = ? AND chunks.document = ? AND normalized_content MATCH ?",
                (chunk.id, chunk.document, query),
            ).fetchone():
                found.add(chunk)
        return found

    def text(self, chunk: Chunk) -> str:
        if self.withdrawn(chunk.source_digest):
            raise OcError(R.RETRIEVAL_WITHDRAWN, "this text is no longer kept")
        row = (
            self._partitions[chunk.partition]
            .execute(
                "SELECT body FROM content JOIN chunks ON chunks.id = content.rowid"
                " WHERE chunks.id = ? AND chunks.document = ?",
                (chunk.id, chunk.document),
            )
            .fetchone()
        )
        if row is None:
            raise OcError(R.RETRIEVAL_WITHDRAWN, "this text is no longer kept")
        text: str = row[0]
        if digest_bytes(text.encode()) != chunk.locator.span_digest:
            raise OcError(R.RETRIEVAL_STORE_DAMAGED, "stored text differs from its digest")
        return text

    # Vectors ---------------------------------------------------------------

    def put_vector(
        self, chunk: Chunk, model: str, vector: Sequence[float], policy: str, decision: str
    ) -> None:
        if self.withdrawn(chunk.source_digest):
            return
        data = struct.pack(f"<{len(vector)}d", *vector)
        connection = self._partitions[chunk.partition]
        with self._writing(connection):
            connection.execute(
                "INSERT OR REPLACE INTO vectors"
                " SELECT id, ?, ?, ?, ? FROM chunks"
                " WHERE id = ? AND span_digest = ? AND document = ?",
                (
                    model,
                    data,
                    policy,
                    decision,
                    chunk.id,
                    chunk.locator.span_digest,
                    chunk.document,
                ),
            )

    def vector(
        self, chunk: Chunk, model: str, policy: str | None = None, decision: str | None = None
    ) -> tuple[float, ...] | None:
        if self.withdrawn(chunk.source_digest):
            return None
        row = (
            self._partitions[chunk.partition]
            .execute(
                "SELECT v.vector FROM vectors v JOIN chunks c ON v.chunk = c.id"
                " WHERE c.id = ? AND c.span_digest = ? AND c.document = ? AND v.model = ?"
                " AND (? IS NULL OR (v.policy = ? AND v.decision = ?))",
                (
                    chunk.id,
                    chunk.locator.span_digest,
                    chunk.document,
                    model,
                    policy,
                    policy,
                    decision,
                ),
            )
            .fetchone()
        )
        return struct.unpack(f"<{len(row[0]) // 8}d", row[0]) if row else None

    # Derived artifacts -----------------------------------------------------

    def put_derived(
        self, key: str, kind: str, payload: Any, parents: Iterable[str], policy_revision: str
    ) -> None:
        """Keep something made from sources or from other derived artifacts.

        `parents` are source digests or keys of derived artifacts. Every one has
        to be present, so nothing can be kept whose origin is not known.
        """
        made_from = sorted(set(parents))
        if not made_from:
            raise OcError(Reason.EVIDENCE_MISSING, "a derived artifact names no origin")
        if self.withdrawn(key) or next(self.with_digest(key), None) is not None:
            raise OcError(Reason.DUPLICATE_ID, "a cache key cannot name a source digest")
        partition = SENSITIVITIES[0]
        for parent in made_from:
            found = self._sensitivity(parent)
            if found is None or self.withdrawn(parent):
                raise OcError(Reason.UNKNOWN_SOURCE, "an origin is not in the store")
            partition = max(partition, found, key=SENSITIVITIES.index)
        if self._reaches(made_from, key):
            raise OcError(Reason.DUPLICATE_ID, "an artifact cannot be made from itself")
        self._delete_derived([key])
        with self._writing(self._partitions[partition]) as connection:
            connection.execute(
                "INSERT INTO derived VALUES (?, ?, ?, ?)",
                (key, kind, policy_revision, canonical_bytes(payload).decode()),
            )
            connection.executemany(
                "INSERT INTO parents VALUES (?, ?)", [(key, parent) for parent in made_from]
            )

    def _sensitivity(self, name: str) -> str | None:
        """The strictest partition holding this source digest or artifact key."""
        found = None
        for partition, connection in self._partitions.items():  # from least to most strict
            if connection.execute(
                "SELECT 1 FROM documents WHERE digest = ?"
                " UNION SELECT 1 FROM derived WHERE key = ?",
                (name, name),
            ).fetchone():
                found = partition
        return found

    def _lineage(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for connection in self._partitions.values():
            for child, parent in connection.execute("SELECT child, parent FROM parents"):
                found.setdefault(child, []).append(parent)
        return found

    def _reaches(self, start: Iterable[str], goal: str) -> bool:
        return goal in self._origins(start)

    def _origins(self, start: Iterable[str]) -> set[str]:
        lineage, queue = self._lineage(), list(start)
        seen = set(queue)
        while queue:
            for parent in lineage.get(queue.pop(), ()):
                if parent not in seen:
                    seen.add(parent)
                    queue.append(parent)
        return seen

    def get_derived(self, key: str, gate: Gate) -> Any | None:
        """A derived artifact, if every source behind it may still be used now."""
        for connection in self._partitions.values():
            row = connection.execute(
                "SELECT payload, policy FROM derived WHERE key = ?", (key,)
            ).fetchone()
            if row is None:
                continue
            if row[1] != gate.policy_revision:
                return None
            lineage = self._lineage()
            origins = self._origins([key])
            if any(
                self.withdrawn(name)
                or (name in lineage and next(self.with_digest(name), None) is not None)
                for name in origins
            ):
                return None
            if any(
                self._derived_policy(name) != gate.policy_revision
                for name in origins & lineage.keys()
            ):
                return None
            for name in origins - lineage.keys():
                documents = list(self.with_digest(name))
                if not documents:
                    return None
                for document in documents:
                    if self.refusal(document, gate) is not None:
                        return None
            return json.loads(row[0])
        return None

    def _derived_policy(self, key: str) -> str | None:
        for connection in self._partitions.values():
            row = connection.execute("SELECT policy FROM derived WHERE key = ?", (key,)).fetchone()
            if row is not None:
                return str(row[0])
        return None

    def refusal(self, document: Document, gate: Gate) -> str | None:
        """Why a whole document cannot be used now, or None."""
        if self.withdrawn(document.source.digest):
            return R.RETRIEVAL_WITHDRAWN.value
        if document.recorded_at > gate.as_of:
            return R.RETRIEVAL_NOT_YET_RECORDED.value
        if document.superseded_at is not None and document.superseded_at <= gate.as_of:
            return R.RETRIEVAL_SUPERSEDED.value
        # Generic derived objects only carry source digests, so every retained
        # span must pass as well as the whole-source check.
        spans = (None, *(chunk.locator for chunk in self.chunks(document)))
        for span in spans:
            for action in (Action.RETRIEVE_LOCAL, Action.STORE, Action.INDEX):
                if (refusal := gate.check(document.source, span, action).refusal) is not None:
                    return refusal.value
        return None

    # Invalidation ----------------------------------------------------------

    def withdrawn(self, digest: str) -> bool:
        return (
            self._control.execute(
                "SELECT 1 FROM withdrawals WHERE digest = ?", (digest,)
            ).fetchone()
            is not None
        )

    def withdraw(self, digest: str, reason_code: str, at: str) -> dict[str, Any]:
        """Remove a source and everything made from it, and refuse it from now on.

        Only its digest, the reason and the time are kept. Repeating is harmless.
        """
        parse_time(at)
        self._control.execute(
            "INSERT OR IGNORE INTO withdrawals (digest, reason_code, at) VALUES (?, ?, ?)",
            (digest, reason_code, at),
        )
        purged = self._purge([digest])
        self._mark_purged([digest])
        return {"digest": digest, "reason_code": reason_code, "at": at} | purged

    def _mark_purged(self, digests: Iterable[str]) -> None:
        self._control.executemany(
            "UPDATE withdrawals SET purged = 1 WHERE digest = ?", [(d,) for d in digests]
        )

    def supersede(self, old: SourceRef, new: SourceRef, at: str) -> dict[str, Any]:
        """A correction: `new` replaces `old` from `at`. What was made from `old` goes.

        The old source stays for questions about an earlier time.
        """
        parse_time(at)
        before = self.document(old)
        if before is None or self.document(new) is None or document_key(old) == document_key(new):
            raise OcError(Reason.UNKNOWN_SOURCE, "a correction needs two indexed sources")
        partition = self._partitions[before.source.sensitivity]
        with self._writing(partition):
            partition.execute(
                "UPDATE documents SET superseded_at = ? WHERE key = ?", (at, before.key)
            )
            partition.execute(
                "DELETE FROM vectors WHERE chunk IN (SELECT id FROM chunks WHERE document = ?)",
                (before.key,),
            )
        gone = descendants(self._lineage(), [old.digest])
        self._delete_derived(gone)
        self._compact()
        return {"digest": old.digest, "at": at, "derived": len(gone)}

    def reconcile(self, gate: Gate) -> dict[str, Any]:
        """Drop what the current policy no longer allows to be kept.

        Run after any policy or review change, and when opening a store that was
        not in use. Reads are checked in any case. This removes the bytes.
        """
        gone: set[str] = set()
        refused: set[str] = set()
        erased_metadata = False
        for document in self.all_documents():
            spans = [chunk.locator for chunk in self.chunks(document)]
            keep = (Action.STORE, Action.INDEX)
            if any(
                gate.check(document.source, span, action).refusal is not None
                for span in spans
                for action in keep
            ):
                gone.add(document.source.digest)
                continue
            if self.refusal(document, gate) is not None:
                refused.add(document.source.digest)
                if document.metadata != _EMPTY_METADATA and any(
                    gate.check(document.source, None, action).refusal is not None
                    for action in (*keep, Action.RETRIEVE_LOCAL)
                ):
                    self._partitions[document.source.sensitivity].execute(
                        "UPDATE documents SET metadata = '{}' WHERE key = ?", (document.key,)
                    )
                    erased_metadata = True
        stale = [
            key
            for connection in self._partitions.values()
            for (key,) in connection.execute(
                "SELECT key FROM derived WHERE policy != ?", (gate.policy_revision,)
            )
        ]
        purged = self._purge(gone)
        vectors = self._drop_vectors(gate)
        discarded = set(stale) | descendants(self._lineage(), (*stale, *refused, *vectors))
        if discarded:
            self._delete_derived(discarded)
        if discarded or vectors or erased_metadata:
            self._compact()
        return purged

    def _drop_vectors(self, gate: Gate) -> set[str]:
        removed: set[str] = set()
        for document in self.all_documents():
            for chunk in self.chunks(document):
                decision = gate.check(document.source, chunk.locator, Action.EMBED)
                search = gate.check(document.source, chunk.locator, Action.RETRIEVE_LOCAL)
                revoked = decision.refusal is not None or search.refusal is not None
                rows = (
                    self._partitions[chunk.partition]
                    .execute(
                        "DELETE FROM vectors WHERE chunk = ?"
                        " AND (? OR policy IS NULL OR policy != ?)",
                        (chunk.id, revoked, gate.policy_revision),
                    )
                    .rowcount
                )
                if rows:
                    removed.add(document.source.digest)
        return removed

    def _present(self, digest: str) -> bool:
        if next(self.with_digest(digest), None) is not None:
            return True
        return any(digest in parents for parents in self._lineage().values())

    def _purge(self, digests: Collection[str]) -> dict[str, int]:
        if not digests:
            return {"documents": 0, "chunks": 0, "derived": 0}
        gone = descendants(self._lineage(), digests)
        self._delete_derived(gone)
        documents = chunks = 0
        for connection in self._partitions.values():
            with self._writing(connection):
                for digest in sorted(digests):
                    ids = connection.execute(
                        "SELECT c.id FROM chunks c JOIN documents d ON d.key = c.document"
                        " WHERE d.digest = ?",
                        (digest,),
                    ).fetchall()
                    connection.executemany("DELETE FROM content WHERE rowid = ?", ids)
                    connection.executemany("DELETE FROM normalized_content WHERE rowid = ?", ids)
                    connection.executemany("DELETE FROM vectors WHERE chunk = ?", ids)
                    connection.executemany("DELETE FROM chunks WHERE id = ?", ids)
                    documents += connection.execute(
                        "DELETE FROM documents WHERE digest = ?", (digest,)
                    ).rowcount
                    chunks += len(ids)
        self._compact()
        return {"documents": documents, "chunks": chunks, "derived": len(gone)}

    def _delete_derived(self, keys: Iterable[str]) -> None:
        rows = [(key,) for key in keys]
        for connection in self._partitions.values():
            with self._writing(connection):
                connection.executemany("DELETE FROM derived WHERE key = ?", rows)
                connection.executemany("DELETE FROM parents WHERE child = ?", rows)

    def _compact(self) -> None:
        """Rewrite the files, so that deleted text does not stay in free pages."""
        for connection in self._partitions.values():
            connection.execute("INSERT INTO content(content) VALUES ('optimize')")
            connection.execute(
                "INSERT INTO normalized_content(normalized_content) VALUES ('optimize')"
            )
            connection.execute("VACUUM")


def _close(connections: Iterable[sqlite3.Connection]) -> None:
    for connection in connections:
        connection.close()


def _chunks(data: bytes) -> Iterator[tuple[Locator, str]]:
    count = data.count(b"\n") + (not data.endswith(b"\n") and bool(data))
    for first in range(1, count + 1, CHUNK_LINES):
        last = min(first + CHUNK_LINES - 1, count)
        span = line_span(data, first, last)
        yield Locator(first, last, digest_bytes(span)), span.decode("utf-8")
