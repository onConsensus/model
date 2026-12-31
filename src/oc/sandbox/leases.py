"""Exclusive, expiring write leases.

A lease lets one writer change a set of paths on top of one base revision until
it expires. Every lease gets a larger token than all before it. Whoever accepts
a writer's work calls `verify` with that token first, so a writer that was
paused past its expiry cannot overwrite its successor's work.

Callers pass the time. The store refuses a time earlier than one it has seen,
since that would revive an expired lease.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import unicodedata
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from oc.core.canonical import loads, pretty
from oc.core.contracts import SCHEMA_VERSION, parse_time
from oc.core.errors import OcError
from oc.core.paths import safe_relpath
from oc.core.schema import validate
from oc.sandbox.reasons import SandboxReason as R

MAX_LEASE = dt.timedelta(hours=8)
_TABLES = """
CREATE TABLE IF NOT EXISTS leases (
    token INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    repository TEXT NOT NULL,
    base_revision TEXT NOT NULL,
    writer TEXT NOT NULL,
    scope TEXT NOT NULL,
    acquired_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('active', 'released', 'expired')),
    task_digest TEXT
) STRICT;
CREATE TABLE IF NOT EXISTS clock (id INTEGER PRIMARY KEY CHECK (id = 1), seen TEXT NOT NULL) STRICT;
"""


@dataclass(frozen=True, slots=True)
class Lease:
    token: int
    task_id: str
    repository: str
    base_revision: str
    writer: str
    scope: tuple[str, ...]
    acquired_at: str
    expires_at: str
    state: str
    task_digest: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "token": self.token,
            "task_id": self.task_id,
            "repository": self.repository,
            "base_revision": self.base_revision,
            "writer": self.writer,
            "scope": list(self.scope),
            "acquired_at": self.acquired_at,
            "expires_at": self.expires_at,
            "state": self.state,
        } | ({"task_digest": self.task_digest} if self.task_digest is not None else {})

    def covers(self, path: str) -> bool:
        """Whether `path` is inside the scope, compared exactly."""
        parts = safe_relpath(path).parts
        return any(parts[: len(s)] == s for s in (safe_relpath(x).parts for x in self.scope))


def _folded(path: str) -> tuple[str, ...]:
    # Two spellings that name one file on a case-insensitive disk must conflict.
    return tuple(unicodedata.normalize("NFC", p).casefold() for p in safe_relpath(path).parts)


def overlaps(left: Sequence[str], right: Sequence[str]) -> bool:
    """True if any path in one scope equals, contains or is inside one in the other."""
    for a in map(_folded, left):
        for b in map(_folded, right):
            shared = min(len(a), len(b))
            if a[:shared] == b[:shared]:
                return True
    return False


class LeaseStore:
    """Leases in one local SQLite file, safe for several processes."""

    def __init__(self, path: Path) -> None:
        self._path = path
        with closing(self._connect()) as db:
            db.executescript(_TABLES)
            db.execute("BEGIN IMMEDIATE")
            if not any(
                row["name"] == "task_digest" for row in db.execute("PRAGMA table_info(leases)")
            ):
                db.execute("ALTER TABLE leases ADD COLUMN task_digest TEXT")
            db.execute("COMMIT")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous = FULL")
        return db

    @contextmanager
    def _at(self, now: str) -> Iterator[sqlite3.Connection]:
        """One exclusive transaction at time `now`, with overdue leases expired."""
        parse_time(now, "/now")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT seen FROM clock WHERE id = 1").fetchone()
                # The fixed-width UTC format sorts in time order.
                if row is not None and now < row["seen"]:
                    raise OcError(
                        R.SANDBOX_CLOCK_REVERSED, "the time is earlier than one already recorded"
                    )
                db.execute("INSERT OR REPLACE INTO clock (id, seen) VALUES (1, ?)", (now,))
                db.execute(
                    "UPDATE leases SET state = 'expired'"
                    " WHERE state = 'active' AND expires_at <= ?",
                    (now,),
                )
                # Keep the expiry and the clock even if the request is refused.
                db.execute("SAVEPOINT request")
                try:
                    yield db
                except BaseException:
                    db.execute("ROLLBACK TO request")
                    db.execute("COMMIT")
                    raise
                db.execute("COMMIT")
            finally:
                if db.in_transaction:
                    db.execute("ROLLBACK")

    @staticmethod
    def _lease(row: sqlite3.Row) -> Lease:
        data = dict(row)
        data["scope"] = tuple(loads(data["scope"].encode()))
        return Lease(**data)

    def acquire(
        self,
        *,
        task_id: str,
        repository: str,
        base_revision: str,
        writer: str,
        scope: Sequence[str],
        now: str,
        expires_at: str,
        task_digest: str | None = None,
    ) -> Lease:
        """Take a lease, or raise SANDBOX_LEASE_HELD.

        The same writer asking twice is also refused: it may be two processes.
        Use `renew` with the token to continue.
        """
        self._check_expiry(now, expires_at)
        lease = Lease(
            0, task_id, repository, base_revision, writer, tuple(sorted(set(scope))), now,
            expires_at, "active", task_digest,
        )  # fmt: skip
        validate(lease.to_dict() | {"token": 1}, "v1/sandbox/lease.schema.json")
        for path in lease.scope:
            safe_relpath(path)
        with self._at(now) as db:
            rows = db.execute(
                "SELECT * FROM leases WHERE state = 'active' AND repository = ? COLLATE NOCASE",
                (repository,),
            )
            if any(overlaps(lease.scope, self._lease(row).scope) for row in rows):
                raise OcError(R.SANDBOX_LEASE_HELD, "another lease covers one of these paths")
            token = db.execute(
                "INSERT INTO leases (task_id, repository, base_revision, writer, scope,"
                " acquired_at, expires_at, state, task_digest)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)",
                (task_id, repository, base_revision, writer, pretty(list(lease.scope)), now,
                 expires_at, task_digest),
            ).lastrowid  # fmt: skip
            return self._get(db, token or 0)

    def verify(self, token: int, *, writer: str, base_revision: str, now: str) -> Lease:
        """Return the lease if it is active and matches, else raise."""
        with self._at(now) as db:
            return self._active(db, token, writer, base_revision)

    def renew(
        self, token: int, *, writer: str, base_revision: str, now: str, expires_at: str
    ) -> Lease:
        """Extend an active lease. An expired one cannot be revived."""
        self._check_expiry(now, expires_at)
        with self._at(now) as db:
            lease = self._active(db, token, writer, base_revision)
            if expires_at < lease.expires_at:
                raise OcError(R.SANDBOX_LEASE_INVALID, "a renewal cannot shorten a lease")
            db.execute("UPDATE leases SET expires_at = ? WHERE token = ?", (expires_at, token))
            return self._get(db, token)

    def release(self, token: int, *, writer: str, base_revision: str, now: str) -> Lease:
        with self._at(now) as db:
            self._active(db, token, writer, base_revision)
            db.execute("UPDATE leases SET state = 'released' WHERE token = ?", (token,))
            return self._get(db, token)

    def recover(self, now: str) -> list[Lease]:
        """Expire overdue leases and return every lease that ended that way."""
        with self._at(now) as db:
            rows = db.execute("SELECT * FROM leases WHERE state = 'expired' ORDER BY token")
            return [self._lease(row) for row in rows]

    def _get(self, db: sqlite3.Connection, token: int) -> Lease:
        row = db.execute("SELECT * FROM leases WHERE token = ?", (token,)).fetchone()
        if row is None:
            raise OcError(R.SANDBOX_LEASE_INVALID, "no such lease")
        return self._lease(row)

    def _active(self, db: sqlite3.Connection, token: int, writer: str, base_revision: str) -> Lease:
        lease = self._get(db, token)
        if lease.writer != writer or lease.base_revision != base_revision:
            raise OcError(R.SANDBOX_LEASE_INVALID, "the lease has another writer or base revision")
        if lease.state == "expired":
            raise OcError(R.SANDBOX_LEASE_EXPIRED, "the lease has expired")
        if lease.state != "active":
            raise OcError(R.SANDBOX_LEASE_INVALID, "the lease was released")
        return lease

    @staticmethod
    def _check_expiry(now: str, expires_at: str) -> None:
        length = parse_time(expires_at, "/expires_at") - parse_time(now, "/now")
        if not dt.timedelta(0) < length <= MAX_LEASE:
            raise OcError(R.SANDBOX_LEASE_INVALID, "a lease lasts more than 0 and at most 8 hours")
