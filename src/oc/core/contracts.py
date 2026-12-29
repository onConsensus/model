"""Typed views of the v1 contracts.

`from_dict` is the only way untrusted input becomes one of these types. It
checks the version, then the schema, then the rules a schema cannot express.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Self

from oc.core.canonical import digest_object
from oc.core.errors import OcError, Reason
from oc.core.schema import validate

SCHEMA_VERSION = "1.0"
PROJECTS = frozenset({"onconsensus"})


class Status(StrEnum):
    ANSWERED = "ANSWERED"
    NO_DECISION = "NO_DECISION"
    DENIED = "DENIED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class Outcome(StrEnum):
    PASS = "PASS"  # noqa: S105 - not a password
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class Basis(StrEnum):
    STATED = "STATED"
    INFERRED = "INFERRED"
    MEASURED = "MEASURED"
    REPRODUCED = "REPRODUCED"
    HUMAN_APPROVED = "HUMAN_APPROVED"
    READER_VISIBLE = "READER_VISIBLE"


# A basis that claims more than a file's own words needs a source of the kind
# that can carry it. This is necessary, not sufficient: the claim, review and
# reproducibility areas decide whether the record really establishes it.
BASIS_NEEDS_KIND: Mapping[Basis, frozenset[str]] = {
    Basis.MEASURED: frozenset({"evidence_package", "dataset"}),
    Basis.REPRODUCED: frozenset({"evidence_package"}),
    Basis.HUMAN_APPROVED: frozenset({"review_record"}),
    Basis.READER_VISIBLE: frozenset({"publication"}),
}


def check_version(data: Any) -> None:
    """Refuse an unknown major version and any minor newer than this one."""
    version = data.get("schema_version") if isinstance(data, dict) else None
    if version != SCHEMA_VERSION:
        raise OcError(
            Reason.UNSUPPORTED_VERSION,
            f"this build reads schema_version {SCHEMA_VERSION}",
            where="/schema_version",
        )


def parse_time(text: str, where: str = "") -> dt.datetime:
    try:
        return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    except ValueError:
        raise OcError(Reason.INVALID_TIMESTAMP, "not a real UTC time", where=where) from None


def _contract(name: str) -> str:
    return f"v1/core/{name}.schema.json"


@dataclass(frozen=True, slots=True)
class Locator:
    start_line: int
    end_line: int
    span_digest: str

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        if data["end_line"] < data["start_line"]:
            raise OcError(Reason.LOCATOR_INVALID, "end_line is before start_line")
        return cls(data["start_line"], data["end_line"], data["span_digest"])

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_line": self.start_line,
            "end_line": self.end_line,
            "span_digest": self.span_digest,
        }


@dataclass(frozen=True, slots=True)
class SourceRef:
    source_id: str
    project: str
    kind: str
    repository: str
    revision: str
    path: str
    digest: str
    sensitivity: str

    @classmethod
    def from_dict(cls, data: Any) -> Self:
        if isinstance(data, dict) and not data.get("digest"):
            raise OcError(Reason.MISSING_DIGEST, "a source has no digest", where="/digest")
        validate(data, _contract("source_ref"))
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__slots__}


@dataclass(frozen=True, slots=True)
class Budget:
    max_wall_ms: int
    max_tokens: int
    max_cost_microusd: int
    max_tool_calls: int

    def to_dict(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in self.__slots__}


@dataclass(frozen=True, slots=True)
class Task:
    task_id: str
    project: str
    actor_role: str
    purpose: str
    subject_kind: str
    subject_id: str
    as_of: str
    source_refs: tuple[SourceRef, ...]
    policy_revision: str
    budget: Budget
    requested_tools: tuple[str, ...]

    @classmethod
    def from_dict(cls, data: Any, *, known_tools: Iterable[str]) -> Self:
        check_version(data)
        refs = data.get("source_refs")
        if isinstance(refs, list):
            for index, ref in enumerate(refs):
                if isinstance(ref, dict) and not ref.get("digest"):
                    raise OcError(
                        Reason.MISSING_DIGEST,
                        "a source has no digest",
                        where=f"/source_refs/{index}/digest",
                    )
        validate(data, _contract("task"))
        parse_time(data["as_of"], "/as_of")
        if data["project"] not in PROJECTS:
            raise OcError(Reason.PROJECT_MISMATCH, "unknown project", where="/project")
        sources = tuple(SourceRef.from_dict(ref) for ref in data["source_refs"])
        for index, source in enumerate(sources):
            if source.project != data["project"]:
                raise OcError(
                    Reason.PROJECT_MISMATCH,
                    "a source belongs to another project",
                    where=f"/source_refs/{index}/project",
                )
        if len({source.source_id for source in sources}) != len(sources):
            raise OcError(Reason.DUPLICATE_ID, "source_id is repeated", where="/source_refs")
        if set(data["requested_tools"]) - set(known_tools):
            raise OcError(
                Reason.UNKNOWN_TOOL, "a requested tool is not registered", where="/requested_tools"
            )
        return cls(
            task_id=data["task_id"],
            project=data["project"],
            actor_role=data["actor_role"],
            purpose=data["purpose"],
            subject_kind=data["subject"]["kind"],
            subject_id=data["subject"]["id"],
            as_of=data["as_of"],
            source_refs=sources,
            policy_revision=data["policy_revision"],
            budget=Budget(**data["budget"]),
            requested_tools=tuple(data["requested_tools"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "task_id": self.task_id,
            "project": self.project,
            "actor_role": self.actor_role,
            "purpose": self.purpose,
            "subject": {"kind": self.subject_kind, "id": self.subject_id},
            "as_of": self.as_of,
            "source_refs": [source.to_dict() for source in self.source_refs],
            "policy_revision": self.policy_revision,
            "budget": self.budget.to_dict(),
            "requested_tools": list(self.requested_tools),
        }

    @property
    def digest(self) -> str:
        return digest_object("task", self.to_dict())

    def source(self, source_id: str) -> SourceRef:
        for source in self.source_refs:
            if source.source_id == source_id:
                return source
        raise OcError(Reason.UNKNOWN_SOURCE, "the task does not list this source")


@dataclass(frozen=True, slots=True)
class Decision:
    """The outcome of one machine check. There is no way to express an approval."""

    check: str
    subject_digest: str
    policy_revision: str
    as_of: str
    outcome: Outcome
    reason_codes: tuple[str, ...]
    decided_by: str
    required: bool = True

    def __post_init__(self) -> None:
        if (self.outcome is Outcome.PASS) == bool(self.reason_codes):
            raise OcError(
                Reason.SCHEMA_INVALID, "reason codes are for, and required by, FAIL and UNKNOWN"
            )

    @classmethod
    def from_dict(cls, data: Any) -> Self:
        check_version(data)
        validate(data, _contract("decision"))
        parse_time(data["as_of"], "/as_of")
        return cls(
            check=data["check"],
            subject_digest=data["subject_digest"],
            policy_revision=data["policy_revision"],
            as_of=data["as_of"],
            outcome=Outcome(data["outcome"]),
            reason_codes=tuple(data["reason_codes"]),
            decided_by=data["decided_by"]["id"],
            required=data["required"],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "check": self.check,
            "subject_digest": self.subject_digest,
            "policy_revision": self.policy_revision,
            "as_of": self.as_of,
            "required": self.required,
            "outcome": self.outcome.value,
            "reason_codes": sorted({str(code) for code in self.reason_codes}),
            "decided_by": {"kind": "machine", "id": self.decided_by},
        }


@dataclass(frozen=True, slots=True)
class Support:
    source_id: str
    locator: Locator

    def to_dict(self) -> dict[str, Any]:
        return {"source_id": self.source_id, "locator": self.locator.to_dict()}


@dataclass(frozen=True, slots=True)
class Assertion:
    text: str
    basis: Basis
    support: tuple[Support, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "basis": self.basis.value,
            "support": [item.to_dict() for item in self.support],
        }


@dataclass(frozen=True, slots=True)
class Unknown:
    code: str
    subject: str

    def to_dict(self) -> dict[str, str]:
        return {"code": str(self.code), "subject": self.subject}


@dataclass(frozen=True, slots=True)
class Artifact:
    name: str
    contract: str | None
    digest: str

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "contract": self.contract, "digest": self.digest}


@dataclass(frozen=True, slots=True)
class HumanAction:
    role: str
    action: str
    reason_codes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "action": self.action,
            "reason_codes": sorted({str(code) for code in self.reason_codes}),
        }


@dataclass(frozen=True, slots=True)
class Usage:
    tokens: int = 0
    cost_microusd: int = 0
    tool_calls: int = 0

    def to_dict(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in self.__slots__}


@dataclass(frozen=True, slots=True)
class Receipt:
    task_id: str
    task_digest: str
    project: str
    as_of: str
    policy_revision: str
    status: Status
    producer_id: str
    producer_version: str
    next_human_action: HumanAction
    assertions: tuple[Assertion, ...] = ()
    evidence_refs: tuple[SourceRef, ...] = ()
    decisions: tuple[Decision, ...] = ()
    unknowns: tuple[Unknown, ...] = ()
    artifacts: tuple[Artifact, ...] = ()
    usage: Usage = field(default_factory=Usage)

    @classmethod
    def for_task(cls, task: Task, **members: Any) -> Self:
        receipt = cls(
            task_id=task.task_id,
            task_digest=task.digest,
            project=task.project,
            as_of=task.as_of,
            policy_revision=task.policy_revision,
            **members,
        )
        receipt.check()
        return receipt

    def check(self) -> None:
        """Rules every receipt must satisfy, whichever area produced it."""
        for decision in self.decisions:
            if decision.policy_revision != self.policy_revision or decision.as_of != self.as_of:
                raise OcError(
                    Reason.POLICY_REVISION_MISMATCH, "a decision was made under other terms"
                )
        kinds = {source.source_id: source.kind for source in self.evidence_refs}
        if len(kinds) != len(self.evidence_refs):
            raise OcError(Reason.DUPLICATE_ID, "source_id is repeated", where="/evidence_refs")
        for assertion in self.assertions:
            if not assertion.support:
                raise OcError(Reason.EVIDENCE_MISSING, "an assertion has no support")
            needed = BASIS_NEEDS_KIND.get(assertion.basis)
            for support in assertion.support:
                if support.source_id not in kinds:
                    raise OcError(
                        Reason.EVIDENCE_MISSING, "an assertion cites a source that was not verified"
                    )
                if needed is not None and kinds[support.source_id] not in needed:
                    raise OcError(
                        Reason.AUTHORITY_UNPROVEN,
                        f"this kind of source cannot establish {assertion.basis.value}",
                    )
        required = [decision for decision in self.decisions if decision.required]
        if self.status is Status.ANSWERED:
            if not required:
                raise OcError(Reason.CHECK_NOT_RUN, "ANSWERED without any required check")
            if any(decision.outcome is not Outcome.PASS for decision in required):
                raise OcError(Reason.CHECK_NOT_RUN, "ANSWERED while a required check did not pass")
        elif self.assertions:
            raise OcError(Reason.CHECK_NOT_RUN, "only an ANSWERED receipt may carry assertions")

    def _body(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "task_id": self.task_id,
            "task_digest": self.task_digest,
            "project": self.project,
            "as_of": self.as_of,
            "policy_revision": self.policy_revision,
            "status": self.status.value,
            "assertions": [item.to_dict() for item in self.assertions],
            "evidence_refs": [item.to_dict() for item in self.evidence_refs],
            "decisions": [item.to_dict() for item in self.decisions],
            "unknowns": [item.to_dict() for item in self.unknowns],
            "artifacts": [item.to_dict() for item in self.artifacts],
            "usage": self.usage.to_dict(),
            "producer": {"id": self.producer_id, "version": self.producer_version},
            "next_human_action": self.next_human_action.to_dict(),
        }

    @property
    def digest(self) -> str:
        return digest_object("receipt", self._body())

    def to_dict(self) -> dict[str, Any]:
        self.check()
        data = self._body() | {"receipt_digest": self.digest}
        validate(data, _contract("receipt"))
        return data

    def with_artifact(self, artifact: Artifact) -> Receipt:
        return replace(self, artifacts=(*self.artifacts, artifact))

    @classmethod
    def from_dict(cls, data: Any) -> Self:
        """Parse a stored receipt and verify its digest and rules."""
        check_version(data)
        validate(data, _contract("receipt"))
        parse_time(data["as_of"], "/as_of")
        action = data["next_human_action"]
        receipt = cls(
            task_id=data["task_id"],
            task_digest=data["task_digest"],
            project=data["project"],
            as_of=data["as_of"],
            policy_revision=data["policy_revision"],
            status=Status(data["status"]),
            producer_id=data["producer"]["id"],
            producer_version=data["producer"]["version"],
            next_human_action=HumanAction(
                action["role"], action["action"], tuple(action["reason_codes"])
            ),
            assertions=tuple(
                Assertion(
                    item["text"],
                    Basis(item["basis"]),
                    tuple(
                        Support(s["source_id"], Locator.from_dict(s["locator"]))
                        for s in item["support"]
                    ),
                )
                for item in data["assertions"]
            ),
            evidence_refs=tuple(SourceRef.from_dict(item) for item in data["evidence_refs"]),
            decisions=tuple(Decision.from_dict(item) for item in data["decisions"]),
            unknowns=tuple(Unknown(item["code"], item["subject"]) for item in data["unknowns"]),
            artifacts=tuple(Artifact(**item) for item in data["artifacts"]),
            usage=Usage(**data["usage"]),
        )
        receipt.check()
        if receipt.digest != data["receipt_digest"]:
            raise OcError(
                Reason.DIGEST_MISMATCH, "the receipt was changed", where="/receipt_digest"
            )
        return receipt
