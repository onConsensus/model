"""Deterministic local implementations of the interfaces, for fixtures and tests.

They read a bundle directory and nothing else: no network, no clock, no model.
The owning areas replace them; this module stays as the reference behaviour.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from oc.core.canonical import digest_object, load_file, loads
from oc.core.contracts import Locator, SourceRef, Task, check_version, parse_time
from oc.core.errors import OcError, Reason
from oc.core.interfaces import (
    Action,
    ClaimSupport,
    ClaimView,
    RightsDecision,
    RightsResult,
    SourceResolver,
)
from oc.core.paths import read_verified
from oc.core.schema import validate


class DirectoryResolver:
    """Reads sources below one directory and verifies every digest."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def read(self, source: SourceRef) -> bytes:
        return read_verified(self._root, source.path, source.digest)


class SnapshotPolicy:
    """Evaluates a policy_snapshot document. Anything not granted is UNKNOWN."""

    def __init__(self, document: Any) -> None:
        check_version(document)
        validate(document, "v1/core/policy_snapshot.schema.json")
        self._project = document["project"]
        self._rules = document["rules"]
        self.revision = digest_object("policy_snapshot", document)

    @classmethod
    def load(cls, path: Path) -> SnapshotPolicy:
        return cls(load_file(path))

    def evaluate(
        self,
        subject: SourceRef,
        span: Locator | None,
        action: Action,
        audience: str,
        as_of: str,
        policy_revision: str,
    ) -> RightsDecision:
        now = parse_time(as_of)
        result, expires = RightsResult.UNKNOWN, None
        if policy_revision == self.revision and subject.project == self._project:
            for rule in self._rules:
                if (rule["source_id"], rule["action"]) != (subject.source_id, action.value):
                    continue
                if rule["result"] == "DENY":  # a refusal does not expire into permission
                    result, expires = RightsResult.DENY, None
                    break
                if parse_time(rule["expires"]) > now:
                    result, expires = RightsResult.ALLOW, rule["expires"]
        body = {
            "action": action.value,
            "as_of": as_of,
            "audience": audience,
            "expires": expires,
            "policy_revision": self.revision,
            "result": result.value,
            "subject": subject.to_dict(),
            "span": span.to_dict() if span else None,
        }
        return RightsDecision(
            result=result,
            policy_revision=self.revision,
            decision_digest=digest_object("rights_decision", body),
            expires=expires,
        )


class RecordClaims:
    """Finds claims in the task's claim_record sources."""

    def __init__(self, task: Task, resolver: SourceResolver) -> None:
        self._task = task
        self._resolver = resolver

    def claim(self, claim_id: str, as_of: str) -> ClaimView:
        found: ClaimView | None = None
        for source in self._task.source_refs:
            if source.kind != "claim_record":
                continue
            document = loads(self._resolver.read(source))
            check_version(document)
            validate(document, "v1/core/claim.schema.json")
            if document["project"] != self._task.project:
                raise OcError(Reason.PROJECT_MISMATCH, "claim record belongs to another project")
            for item in document["claims"]:
                if item["claim_id"] != claim_id:
                    continue
                if found is not None:
                    raise OcError(Reason.DUPLICATE_ID, "two records define this claim")
                found = ClaimView(
                    claim_id=claim_id,
                    statement=item["statement"],
                    state=item["state"],
                    valid_until=item["valid_until"],
                    support=tuple(
                        ClaimSupport(s["basis"], s["source_id"], Locator.from_dict(s["locator"]))
                        for s in item["support"]
                    ),
                    record_source_id=source.source_id,
                )
        if found is None:
            raise OcError(Reason.CLAIM_UNKNOWN, "no listed record defines this claim")
        return found
