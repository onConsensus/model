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
from oc.retrieval.reasons import RetrievalReason as R
from oc.rights.lineage import descendants
from oc.rights.private import private_directory

SENSITIVITIES = ("public", "internal", "restricted")
CHUNK_LINES = 20
_TOKEN = re.compile(r"[^\W_]+")

_PARTITION = """
CREATE TABLE IF NOT EXISTS documents (
  key TEXT PRIMARY KEY, digest TEXT NOT NULL, place TEXT NOT NULL, source TEXT NOT NULL,
  recorded_at TEXT NOT NULL, purposes TEXT NOT NULL, superseded_at TEXT);
CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY, document TEXT NOT NULL REFERENCES documents(key),
  start_line INTEGER NOT NULL, end_line INTEGER NOT NULL, span_digest TEXT NOT NULL,
  tokens INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS chunks_document ON chunks(document);
CREATE VIRTUAL TABLE IF NOT EXISTS content USING fts5(
  body, tokenize = "unicode61 remove_diacritics 0");
CREATE TABLE IF NOT EXISTS vectors (
  chunk INTEGER NOT NULL, model TEXT NOT NULL, vector BLOB NOT NULL, PRIMARY KEY (chunk, model));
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
    return [token.casefold() for token in _TOKEN.findall(text)]


@dataclass(frozen=True, slots=True)
class Document:
    """An admitted source. `source` is as it was admitted, not as a task describes it."""

    key: str
    source: SourceRef
    recorded_at: str
    purposes: frozenset[str]
    superseded_at: str | None


@dataclass(frozen=True, slots=True)
class Chunk:
    partition: str
    id: int
    locator: Locator
    tokens: int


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

    def __init__(self, directory: Path | None = None, project: str = "onconsensus") -> None:
        if project not in PROJECTS:
            raise OcError(Reason.PROJECT_MISMATCH, "unknown project")
        self.project = project
        self._directory = (
            private_directory(directory, R.RETRIEVAL_STORE_UNSAFE) if directory else None
        )
        opened: list[sqlite3.Connection] = []
        self._closing = finalize(self, _close, opened)
        self._control = self._open("control", _CONTROL, opened)
        self._partitions = {name: self._open(name, _PARTITION, opened) for name in SENSITIVITIES}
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
            file.touch(mode=0o600)
            path = str(file)
        connection = sqlite3.connect(path, isolation_level=None)
        opened.append(connection)
        try:
            connection.execute("PRAGMA secure_delete = ON")
            connection.executescript(schema)
        except sqlite3.DatabaseError:
            self.close()
            raise OcError(R.RETRIEVAL_STORE_DAMAGED, "a partition cannot be read") from None
        return connection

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
        if self.document(source) is not None:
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
        for locator, text in _chunks(data):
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
                    "INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?, NULL)",
                    (
                        key,
                        source.digest,
                        _place(source),
                        canonical_bytes(source.to_dict()).decode(),
                        recorded_at,
                        json.dumps(sorted(purposes)),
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
                "SELECT key, source, recorded_at, purposes, superseded_at FROM documents"  # noqa: S608 - `column` is one of three literals above
                f"{where} ORDER BY key",
                values,
            ).fetchall()
            for key, source, recorded_at, purposes, superseded_at in rows:
                yield Document(
                    key,
                    SourceRef.from_dict(json.loads(source)),
                    recorded_at,
                    frozenset(json.loads(purposes)),
                    superseded_at,
                )

    def chunks(self, document: Document) -> list[Chunk]:
        partition = document.source.sensitivity
        rows = self._partitions[partition].execute(
            "SELECT id, start_line, end_line, span_digest, tokens FROM chunks"
            " WHERE document = ? ORDER BY start_line",
            (document.key,),
        )
        return [
            Chunk(partition, chunk, Locator(first, last, digest), count)
            for chunk, first, last, digest, count in rows
        ]

    def matching(self, partition: str, terms: Sequence[str]) -> set[int]:
        """Chunks that hold any term. Only their numbers: no text is loaded."""
        if not terms:
            return set()
        query = " OR ".join(f'"{term}"' for term in terms)  # terms hold letters and digits only
        rows = self._partitions[partition].execute(
            "SELECT rowid FROM content WHERE content MATCH ?", (query,)
        )
        return {row[0] for row in rows}

    def text(self, chunk: Chunk) -> str:
        row = (
            self._partitions[chunk.partition]
            .execute("SELECT body FROM content WHERE rowid = ?", (chunk.id,))
            .fetchone()
        )
        if row is None:
            raise OcError(R.RETRIEVAL_WITHDRAWN, "this text is no longer kept")
        text: str = row[0]
        if digest_bytes(text.encode()) != chunk.locator.span_digest:
            raise OcError(R.RETRIEVAL_STORE_DAMAGED, "stored text differs from its digest")
        return text

    # Vectors ---------------------------------------------------------------

    def put_vector(self, chunk: Chunk, model: str, vector: Sequence[float]) -> None:
        data = struct.pack(f"<{len(vector)}d", *vector)
        self._partitions[chunk.partition].execute(
            "INSERT OR REPLACE INTO vectors VALUES (?, ?, ?)", (chunk.id, model, data)
        )

    def vector(self, chunk: Chunk, model: str) -> tuple[float, ...] | None:
        row = (
            self._partitions[chunk.partition]
            .execute("SELECT vector FROM vectors WHERE chunk = ? AND model = ?", (chunk.id, model))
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
            lineage = self._lineage()
            for name in self._origins([key]) - lineage.keys():
                documents = list(self.with_digest(name))
                if not documents or self.withdrawn(name):
                    return None
                for document in documents:
                    if self.refusal(document, gate) is not None:
                        return None
            return json.loads(row[0]) if row[1] == gate.policy_revision else None
        return None

    def refusal(self, document: Document, gate: Gate) -> str | None:
        """Why a whole document cannot be used now, or None."""
        if self.withdrawn(document.source.digest):
            return R.RETRIEVAL_WITHDRAWN.value
        if document.recorded_at > gate.as_of:
            return R.RETRIEVAL_NOT_YET_RECORDED.value
        if document.superseded_at is not None and document.superseded_at <= gate.as_of:
            return R.RETRIEVAL_SUPERSEDED.value
        refusal = gate.check(document.source, None, Action.RETRIEVE_LOCAL).refusal
        return refusal.value if refusal else None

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
        self._partitions[before.source.sensitivity].execute(
            "UPDATE documents SET superseded_at = ? WHERE key = ?", (at, before.key)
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
        for document in list(self.all_documents()):
            spans: list[Locator] = [chunk.locator for chunk in self.chunks(document)]
            if any(
                gate.check(document.source, span, action).refusal is not None
                for span in spans
                for action in (Action.STORE, Action.INDEX)
            ):
                gone.add(document.source.digest)
        stale = [
            key
            for connection in self._partitions.values()
            for (key,) in connection.execute(
                "SELECT key FROM derived WHERE policy != ?", (gate.policy_revision,)
            )
        ]
        purged = self._purge(gone)
        self._delete_derived(stale)
        self._drop_vectors(gate)
        self._compact()
        return purged

    def _drop_vectors(self, gate: Gate) -> None:
        for document in list(self.all_documents()):
            for chunk in self.chunks(document):
                if gate.check(document.source, chunk.locator, Action.EMBED).refusal is not None:
                    self._partitions[chunk.partition].execute(
                        "DELETE FROM vectors WHERE chunk = ?", (chunk.id,)
                    )

    def _present(self, digest: str) -> bool:
        if next(self.with_digest(digest), None) is not None:
            return True
        return any(digest in parents for parents in self._lineage().values())

    def _purge(self, digests: Collection[str]) -> dict[str, int]:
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
