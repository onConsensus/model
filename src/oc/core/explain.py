"""Explain a claim from exact, permitted evidence, without a model.

Each step appends a Decision. Rights are checked before a source is opened, and
any required check that does not pass leaves the receipt without assertions.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum

import oc
from oc.core.canonical import digest_bytes
from oc.core.contracts import (
    BASIS_NEEDS_KIND,
    Assertion,
    Basis,
    Decision,
    HumanAction,
    Outcome,
    Receipt,
    SourceRef,
    Status,
    Support,
    Task,
    Unknown,
    Usage,
    parse_time,
)
from oc.core.errors import OcError, Reason
from oc.core.interfaces import (
    Action,
    ClaimStore,
    ClaimView,
    RightsEvaluator,
    RightsResult,
    SourceResolver,
)
from oc.core.paths import line_span

TOOL = "claim.explain"
PRODUCER = "oc.core.explain"
AUDIENCE = "operator"


class CheckLog:
    """Collects the decisions and unknowns of one task."""

    def __init__(self, task: Task, producer: str) -> None:
        self._task = task
        self._producer = producer
        self.decisions: list[Decision] = []
        self.unknowns: list[Unknown] = []

    def passed(self, check: str, subject_digest: str) -> None:
        self._add(check, subject_digest, Outcome.PASS, None, "")

    def stopped(
        self, check: str, subject_digest: str, code: StrEnum, subject: str, *, known: bool = True
    ) -> None:
        """Record FAIL when the check ran and refused, UNKNOWN when it could not decide."""
        outcome = Outcome.FAIL if known else Outcome.UNKNOWN
        self._add(check, subject_digest, outcome, code, subject)

    def _add(
        self, check: str, digest: str, outcome: Outcome, code: StrEnum | None, subject: str
    ) -> None:
        decision = Decision(
            check=check,
            subject_digest=digest,
            policy_revision=self._task.policy_revision,
            as_of=self._task.as_of,
            outcome=outcome,
            reason_codes=(code.value,) if code else (),
            decided_by=self._producer,
        )
        if decision not in self.decisions:
            self.decisions.append(decision)
            if code:
                self.unknowns.append(Unknown(code.value, subject))

    @property
    def clean(self) -> bool:
        return all(d.outcome is Outcome.PASS for d in self.decisions if d.required)

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(sorted({code for d in self.decisions for code in d.reason_codes}))


class PermittedResolver:
    """Checks rights, then the digest, and only then releases bytes.

    Its two outcomes are bytes or OcError. The log says why; the exception
    carries the same code so callers need not inspect the log.
    """

    def __init__(
        self, task: Task, resolver: SourceResolver, rights: RightsEvaluator, log: CheckLog
    ) -> None:
        self._task = task
        self._resolver = resolver
        self._rights = rights
        self._log = log
        self.verified: dict[str, SourceRef] = {}

    def read(self, source: SourceRef) -> bytes:
        if source not in self._task.source_refs:
            raise OcError(Reason.UNKNOWN_SOURCE, "the task does not list this source")
        task, name = self._task, source.source_id
        decision = self._rights.evaluate(
            source, None, Action.RETRIEVE_LOCAL, AUDIENCE, task.as_of, task.policy_revision
        )
        if decision.policy_revision != task.policy_revision:
            code = Reason.POLICY_REVISION_MISMATCH
            self._log.stopped("source-rights", source.digest, code, name, known=False)
            raise OcError(code, "rights were evaluated under another policy")
        if decision.result is not RightsResult.ALLOW:
            denied = decision.result is RightsResult.DENY
            code = Reason.RIGHTS_DENIED if denied else Reason.RIGHTS_UNKNOWN
            self._log.stopped("source-rights", source.digest, code, name, known=denied)
            raise OcError(code, "the policy does not allow this use")
        self._log.passed("source-rights", source.digest)
        try:
            data = self._resolver.read(source)
            if digest_bytes(data) != source.digest:
                raise OcError(Reason.DIGEST_MISMATCH, "content differs from the reference")
        except OcError as error:
            self._log.stopped("source-integrity", source.digest, error.code, name)
            raise
        self._log.passed("source-integrity", source.digest)
        self.verified[name] = source
        return data


def _check_support(task: Task, claim: ClaimView, reader: PermittedResolver, log: CheckLog) -> None:
    if not claim.support:
        log.stopped("claim-support", task.digest, Reason.EVIDENCE_MISSING, claim.claim_id)
    for item in claim.support:
        try:
            source = task.source(item.source_id)
        except OcError as error:
            log.stopped("claim-support", task.digest, error.code, item.source_id, known=False)
            continue
        try:
            data = reader.read(source)
        except OcError:
            continue  # the reader has logged the reason
        needed = BASIS_NEEDS_KIND.get(Basis(item.basis))
        if needed is not None and source.kind not in needed:
            log.stopped("claim-support", source.digest, Reason.AUTHORITY_UNPROVEN, source.source_id)
            continue
        try:
            span = line_span(data, item.locator.start_line, item.locator.end_line)
            if digest_bytes(span) != item.locator.span_digest:
                raise OcError(Reason.LOCATOR_INVALID, "the cited lines have changed")
        except OcError as error:
            log.stopped("claim-support", source.digest, error.code, source.source_id)
            continue
        log.passed("claim-support", source.digest)


def _find_claim(task: Task, store: ClaimStore, log: CheckLog) -> ClaimView | None:
    before = len(log.unknowns)
    try:
        claim = store.claim(task.subject_id, task.as_of)
        # The record itself must be one of the sources that was read and verified.
        task.source(claim.record_source_id)
    except OcError as error:
        if len(log.unknowns) == before:
            log.stopped("claim-record", task.digest, error.code, task.subject_id, known=False)
        return None
    log.passed("claim-record", task.digest)
    return claim


def _next_action(log: CheckLog, status: Status) -> HumanAction:
    codes = log.codes
    if status is Status.ANSWERED:
        return HumanAction("editor", "REVIEW_ASSERTIONS")
    if any(code.startswith("RIGHTS_") or code.startswith("POLICY_") for code in codes):
        return HumanAction("release_owner", "RESOLVE_RIGHTS", codes)
    if Reason.CLAIM_DISPUTED in codes or Reason.CLAIM_WITHDRAWN in codes:
        return HumanAction("editor", "RESOLVE_CLAIM_STATE", codes)
    return HumanAction("author", "SUPPLY_EVIDENCE", codes)


def explain(
    task: Task,
    resolver: SourceResolver,
    rights: RightsEvaluator,
    claims: Callable[[SourceResolver], ClaimStore],
) -> Receipt:
    """Run every check for a claim task and return its receipt.

    `claims` builds the claim store around a reader that enforces rights, so a
    store cannot reach a source the policy withholds.
    """
    if TOOL not in task.requested_tools:
        raise OcError(Reason.TOOL_NOT_REQUESTED, f"the task does not request {TOOL}")
    if task.subject_kind != "claim":
        raise OcError(Reason.SCHEMA_INVALID, "the subject is not a claim", where="/subject/kind")

    log = CheckLog(task, PRODUCER)
    reader = PermittedResolver(task, resolver, rights, log)
    claim: ClaimView | None = None
    calls = 0
    if task.budget.max_tool_calls < 1:
        log.stopped("budget", task.digest, Reason.BUDGET_EXCEEDED, "max_tool_calls")
    else:
        calls = 1
        log.passed("budget", task.digest)
        claim = _find_claim(task, claims(reader), log)

    if claim is not None:
        states = {"disputed": Reason.CLAIM_DISPUTED, "withdrawn": Reason.CLAIM_WITHDRAWN}
        if claim.state == "active":
            log.passed("claim-state", task.digest)
        else:
            code = states.get(claim.state, Reason.CLAIM_UNKNOWN)
            log.stopped("claim-state", task.digest, code, claim.claim_id)
        if parse_time(claim.valid_until) > parse_time(task.as_of):
            log.passed("claim-validity", task.digest)
        else:
            log.stopped("claim-validity", task.digest, Reason.EVIDENCE_STALE, claim.claim_id)
        _check_support(task, claim, reader, log)

    assertions: list[Assertion] = []
    if claim is not None and log.clean:
        status = Status.ANSWERED
        for basis in Basis:
            support = tuple(
                Support(item.source_id, item.locator)
                for item in claim.support
                if item.basis == basis
            )
            if support:
                assertions.append(Assertion(claim.statement, basis, support))
            else:
                # Say what is not known, so silence is not read as support.
                log.unknowns.append(Unknown(Reason.BASIS_NOT_ESTABLISHED, basis.value))
    elif Reason.RIGHTS_DENIED in log.codes:
        status = Status.DENIED
    else:
        status = Status.NO_DECISION

    return Receipt.for_task(
        task,
        status=status,
        producer_id=PRODUCER,
        producer_version=oc.__version__,
        next_human_action=_next_action(log, status),
        assertions=tuple(assertions),
        evidence_refs=tuple(reader.verified[key] for key in sorted(reader.verified)),
        decisions=tuple(log.decisions),
        unknowns=tuple(log.unknowns),
        usage=Usage(tool_calls=calls),
    )
