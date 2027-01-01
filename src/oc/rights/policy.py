"""Decide whether one audience may use one exact source in one way.

The order is fixed. A withdrawal or embargo is checked before any permission,
and a permission counts only when a person confirmed how the terms are read.
Everything the policy leaves open is UNKNOWN, which permits nothing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_object, load_file
from oc.core.contracts import (
    PROJECTS,
    SCHEMA_VERSION,
    Locator,
    SourceRef,
    check_version,
    parse_time,
)
from oc.core.errors import OcError, Reason
from oc.core.interfaces import Action, ReviewRegistry, RightsDecision, RightsResult
from oc.core.paths import safe_relpath
from oc.core.schema import validate
from oc.rights.patterns import matches
from oc.rights.reasons import RightsReason as R

SENSITIVITY = {"public": 0, "internal": 1, "restricted": 2}
MAX_COPY_DEPTH = 4
_ALLOW, _DENY, _UNKNOWN = RightsResult.ALLOW, RightsResult.DENY, RightsResult.UNKNOWN


def instrument_subject(instrument: Mapping[str, Any]) -> str:
    """The digest a `rights_interpretation` receipt has to name."""
    return digest_object("rights.instrument", dict(instrument))


def grant_subject(grant: Mapping[str, Any]) -> str:
    """The digest a `rights_grant` receipt has to name."""
    return digest_object("rights.grant", dict(grant))


def lift_subject(embargo: Mapping[str, Any]) -> str:
    """The digest an `embargo_lift` receipt has to name."""
    return digest_object("rights.embargo", dict(embargo))


@dataclass(frozen=True, slots=True)
class Evaluation:
    """A rights decision with its reasons. It names no path or title."""

    subject_digest: str
    action: Action
    audience: str
    as_of: str
    effective_at: str
    policy_revision: str
    result: RightsResult
    reasons: tuple[R, ...]
    clauses: tuple[str, ...] = ()
    holders: tuple[str, ...] = ()
    obligations: tuple[str, ...] = ()
    receipts: tuple[str, ...] = ()
    expires: str | None = None

    def _body(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "subject_digest": self.subject_digest,
            "action": self.action.value,
            "audience": self.audience,
            "as_of": self.as_of,
            "effective_at": self.effective_at,
            "policy_revision": self.policy_revision,
            "result": self.result.value,
            "reason_codes": [reason.value for reason in self.reasons],
            "clauses": list(self.clauses),
            "holders": list(self.holders),
            "obligations": list(self.obligations),
            "receipts": list(self.receipts),
            "expires": self.expires,
        }

    @property
    def digest(self) -> str:
        return digest_object("rights.evaluation", self._body())

    def to_dict(self) -> dict[str, Any]:
        return self._body() | {"decision_digest": self.digest}

    def narrow(self) -> RightsDecision:
        return RightsDecision(
            result=self.result,
            policy_revision=self.policy_revision,
            decision_digest=self.digest,
            clause="; ".join(self.clauses) or None,
            holder="; ".join(self.holders) or None,
            expires=self.expires,
        )


class NoReviews:
    """Used when no ledger is supplied: nothing has been confirmed by anyone."""

    def decisions(self, subject_digest: str, as_of: str) -> tuple[()]:
        return ()


@dataclass(slots=True)
class _Finding:
    """What the terms say, before the result is fixed."""

    reasons: set[R] = field(default_factory=set)
    denied: bool = False
    clauses: set[str] = field(default_factory=set)
    holders: set[str] = field(default_factory=set)
    obligations: set[str] = field(default_factory=set)
    receipts: set[str] = field(default_factory=set)
    expiries: set[str] = field(default_factory=set)

    def refuse(self, reason: R) -> None:
        self.reasons.add(reason)
        self.denied = True


@dataclass(frozen=True, slots=True)
class _Query:
    subject: SourceRef
    span: Locator | None
    action: Action
    audience: str
    now: str
    paths: tuple[str, ...]  # the path, then the original's path if it is a copy


class RightsPolicy:
    """Implements `oc.core.interfaces.RightsEvaluator`."""

    def __init__(self, document: Any, reviews: ReviewRegistry | None = None) -> None:
        check_version(document)
        validate(document, "v1/rights/policy.schema.json")
        document = deepcopy(document)
        self._policy = document
        self._reviews: ReviewRegistry = reviews or NoReviews()
        self._instruments = _by_id(document["instruments"], "instrument_id")
        self._audiences = _by_id(document["audiences"], "audience")
        self._check()
        self._revoked_grants = {
            grant for item in self._policy["withdrawals"] for grant in item["grants"]
        }
        self._instrument_digests = {
            name: instrument_subject(item) for name, item in self._instruments.items()
        }
        self._grants_by_holder: dict[str, list[Mapping[str, Any]]] = {}
        for grant in sorted(self._policy["grants"], key=lambda item: item["grant_id"]):
            self._grants_by_holder.setdefault(grant["holder"], []).append(grant)
        self.revision = digest_object("rights.policy", document)

    @classmethod
    def load(cls, path: Path, reviews: ReviewRegistry | None = None) -> RightsPolicy:
        return cls(load_file(path), reviews)

    def _check(self) -> None:
        policy = self._policy
        if policy["project"] not in PROJECTS:
            raise OcError(R.RIGHTS_OTHER_PROJECT, "the policy belongs to another project")
        if parse_time(policy["issued_at"]) >= parse_time(policy["valid_until"]):
            raise OcError(R.RIGHTS_POLICY_INVALID, "the policy ends before it starts")
        grants = _by_id(policy["grants"], "grant_id")
        for grant in grants.values():
            source_scope = grant.get("source_scope")
            named_instrument = grant.get("instrument_digest")
            if (source_scope is None) != (named_instrument is None) or (
                "effect" in grant and source_scope is None
            ):
                raise OcError(
                    R.RIGHTS_POLICY_INVALID, "grant needs both an instrument and source scope"
                )
            if source_scope is not None:
                safe_relpath(source_scope["path"])
                if "span" in source_scope:
                    Locator.from_dict(source_scope["span"])
            if parse_time(grant["valid_from"]) >= parse_time(grant["expires"]):
                raise OcError(R.RIGHTS_POLICY_INVALID, "a grant ends before it starts")
        for embargo in _by_id(policy["embargoes"], "embargo_id").values():
            if embargo["until"] is not None:
                parse_time(embargo["until"])
        for withdrawal in _by_id(policy["withdrawals"], "withdrawal_id").values():
            # A misspelt grant would silently leave the real one in force.
            if set(withdrawal["grants"]) - grants.keys():
                raise OcError(R.RIGHTS_POLICY_INVALID, "a withdrawal names an unknown grant")
        for item in (*policy["embargoes"], *policy["withdrawals"]):
            if item["digests"] and item.get("digest_scope") != "whole_source":
                raise OcError(
                    R.RIGHTS_POLICY_INVALID, "declare whether exclusions cover whole sources"
                )
            spans = item.get("spans", ())
            if not (item["paths"] or item["digests"] or spans or item.get("grants")):
                raise OcError(R.RIGHTS_POLICY_INVALID, "an exclusion covers nothing")
            if any(span["end_line"] < span["start_line"] for span in spans):
                raise OcError(R.RIGHTS_POLICY_INVALID, "an exclusion ends before it starts")
        seen: set[tuple[str, str]] = set()
        for scope in policy["scopes"]:
            for revision in scope["revisions"]:
                key = (scope["repository"], revision)
                if key in seen:
                    raise OcError(R.RIGHTS_POLICY_INVALID, "two scopes cover one revision")
                seen.add(key)
            _by_id(scope["rules"], "rule_id")
            for rule in scope["rules"]:
                if bool(rule["instruments"]) == (rule["copy_depth"] is not None):
                    raise OcError(
                        R.RIGHTS_POLICY_INVALID, "a rule needs either terms or a copy depth"
                    )
            for item in (*scope["rules"], *scope["spans"]):
                if set(item["instruments"]) - self._instruments.keys():
                    raise OcError(R.RIGHTS_POLICY_INVALID, "a rule names unknown terms")
            for span in scope["spans"]:
                if span["end_line"] < span["start_line"]:
                    raise OcError(R.RIGHTS_POLICY_INVALID, "a span ends before it starts")

    # Public interface ------------------------------------------------------

    def withdrawn_digests(self, sources: Iterable[SourceRef] = ()) -> frozenset[str]:
        """Whole-file invalidation roots, including inventory-matched path exclusions."""
        withdrawals = self._policy["withdrawals"]
        found = {
            digest
            for item in withdrawals
            for digest in (*item["digests"], *(s["source_digest"] for s in item.get("spans", ())))
        }
        paths = [item for item in withdrawals if item["paths"]]
        for source in sources:
            if source.project != self._policy["project"]:
                continue
            query = _Query(
                source,
                None,
                Action.STORE,
                "",
                self._policy["issued_at"],
                self._paths(source, self._scope(source)),
            )
            if any(self._covers(item, query) for item in paths):
                found.add(source.digest)
        return frozenset(found)

    def revoked_grant_digests(self) -> frozenset[str]:
        """Previously granted sources to recheck against current terms and other grants."""
        return frozenset(
            digest
            for grant in self._policy["grants"]
            if grant["grant_id"] in self._revoked_grants
            for digest in grant["digests"]
        )

    def evaluate(
        self,
        subject: SourceRef,
        span: Locator | None,
        action: Action,
        audience: str,
        as_of: str,
        policy_revision: str,
    ) -> RightsDecision:
        return self.explain(subject, span, action, audience, as_of, policy_revision).narrow()

    def explain(
        self,
        subject: SourceRef,
        span: Locator | None,
        action: Action,
        audience: str,
        as_of: str,
        policy_revision: str,
    ) -> Evaluation:
        if parse_time(as_of).isoformat(timespec="seconds").replace("+00:00", "Z") != as_of:
            raise OcError(Reason.INVALID_TIMESTAMP, "as_of needs a canonical UTC timestamp")
        now = max(as_of, self._policy["issued_at"])
        finding = _Finding()
        scope = self._scope(subject)
        query = _Query(subject, span, action, audience, now, self._paths(subject, scope))
        if policy_revision != self.revision:
            finding.reasons.add(R.RIGHTS_POLICY_MISMATCH)
        elif subject.project != self._policy["project"]:
            finding.refuse(R.RIGHTS_OTHER_PROJECT)
        elif as_of >= self._policy["valid_until"]:
            finding.reasons.add(R.RIGHTS_POLICY_EXPIRED)
        elif span is not None and not 1 <= span.start_line <= span.end_line:
            finding.reasons.add(R.RIGHTS_SPAN_INVALID)
        else:
            self._exclusions(query, finding)
            if as_of < self._policy["issued_at"] and not finding.denied:
                finding.reasons.add(R.RIGHTS_POLICY_NOT_YET_VALID)
            if not finding.reasons:
                self._audience(query, scope, finding)
            if not finding.reasons:
                self._terms(query, scope, finding)
        result = _ALLOW
        if finding.reasons:
            result = _DENY if finding.denied else _UNKNOWN
        else:
            finding.expiries.add(self._policy["valid_until"])
        return Evaluation(
            subject_digest=digest_object(
                "rights.subject",
                {"source": subject.to_dict(), "span": span.to_dict() if span else None},
            ),
            action=action,
            audience=audience,
            as_of=as_of,
            effective_at=now,
            policy_revision=self.revision,
            result=result,
            reasons=tuple(sorted(finding.reasons)),
            clauses=tuple(sorted(finding.clauses)),
            holders=tuple(sorted(finding.holders)),
            obligations=tuple(sorted(finding.obligations)) if result is _ALLOW else (),
            receipts=tuple(sorted(finding.receipts)),
            expires=min(finding.expiries) if result is _ALLOW else None,
        )

    # Which part of the policy applies --------------------------------------

    def _scope(self, subject: SourceRef) -> Mapping[str, Any] | None:
        for scope in self._policy["scopes"]:
            if scope["repository"] == subject.repository and subject.revision in scope["revisions"]:
                found: Mapping[str, Any] = scope
                return found
        return None

    def _rules(self, scope: Mapping[str, Any], path: str) -> list[Mapping[str, Any]]:
        return [
            rule
            for rule in scope["rules"]
            if matches(path, rule["paths"]) and not matches(path, rule["except"])
        ]

    def _paths(self, subject: SourceRef, scope: Mapping[str, Any] | None) -> tuple[str, ...]:
        """Follow copies back to the original, so its exclusions also apply."""
        found = [subject.path]
        while scope and len(found) <= MAX_COPY_DEPTH:
            rules = self._rules(scope, found[-1])
            depths = {rule["copy_depth"] for rule in rules} - {None}
            segments = found[-1].split("/")
            if len(rules) != 1 or not depths or len(segments) <= (depth := depths.pop()):
                break
            found.append("/".join(segments[depth:]))
        return tuple(found)

    def _covers(self, item: Mapping[str, Any], query: _Query) -> bool:
        if query.subject.digest in item["digests"]:
            return True
        for excluded in item.get("spans", ()):
            if query.subject.digest == excluded["source_digest"] and (
                query.span is None or _overlaps(excluded, query.span)
            ):
                return True
        return item["repository"] == query.subject.repository and any(
            matches(path, item["paths"]) for path in query.paths
        )

    # Checks, in order ------------------------------------------------------

    def _exclusions(self, query: _Query, finding: _Finding) -> None:
        for withdrawal in self._policy["withdrawals"]:
            # A withdrawal has no date test: an earlier as_of must not undo it.
            if self._covers(withdrawal, query):
                finding.refuse(R.RIGHTS_WITHDRAWN)
        for embargo in self._policy["embargoes"]:
            if not self._covers(embargo, query):
                continue
            if embargo["until"] is None or query.now < embargo["until"]:
                finding.refuse(R.RIGHTS_EMBARGOED)
            elif not embargo.get("authority_ref") or not self._confirm(
                "embargo_lift",
                lift_subject(embargo),
                query.now,
                finding,
                since=embargo["until"],
                authority=embargo["authority_ref"],
            ):
                # `as_of` is supplied by the caller, so passing the date is not enough.
                finding.reasons.add(R.RIGHTS_LIFT_NOT_CONFIRMED)

    def _audience(self, query: _Query, scope: Mapping[str, Any] | None, finding: _Finding) -> None:
        audience = self._audiences.get(query.audience)
        if audience is None:
            finding.reasons.add(R.RIGHTS_AUDIENCE_UNKNOWN)
        elif self._sensitivity(query, scope) > SENSITIVITY[audience["max_sensitivity"]]:
            finding.refuse(R.RIGHTS_SENSITIVITY)

    def _sensitivity(self, query: _Query, scope: Mapping[str, Any] | None) -> int:
        """The stricter of what the caller declares and what the policy knows."""
        declared = SENSITIVITY[query.subject.sensitivity]
        return max(declared, SENSITIVITY[scope["min_sensitivity"]]) if scope else declared

    def _terms(self, query: _Query, scope: Mapping[str, Any] | None, finding: _Finding) -> None:
        if scope is None:
            finding.reasons.add(R.RIGHTS_REVISION_UNCOVERED)
            return
        names, problem = self._instruments_for(query, scope)
        if problem is not None:
            finding.reasons.add(problem)
            return
        private = query.action is Action.TRANSFER_HOSTED and self._sensitivity(query, scope) > 0
        for name in sorted(names):
            instrument = self._instruments[name]
            finding.clauses.add(instrument["clause"])
            if instrument["holder"] is None:
                finding.reasons.add(R.RIGHTS_HOLDER_UNKNOWN)
                continue
            finding.holders.add(instrument["holder"])
            attempt = _Finding()
            if private:
                attempt.refuse(R.RIGHTS_HOSTED_NOT_PUBLIC)
            else:
                self._instrument(instrument, query, attempt)
            grants = _Finding()
            effects = self._grant_effects(instrument, query, grants)
            if "DENY" in effects:
                attempt.refuse(
                    R.RIGHTS_GRANT_CONFLICT if "ALLOW" in effects else R.RIGHTS_GRANT_REFUSED
                )
            elif R.RIGHTS_GRANT_REFUSED in grants.reasons:
                attempt.reasons |= grants.reasons
            elif "ALLOW" in effects and attempt.reasons:
                attempt.reasons.clear()
                attempt.denied = False
            elif attempt.reasons:
                attempt.reasons |= grants.reasons
            attempt.clauses |= grants.clauses
            attempt.receipts |= grants.receipts
            attempt.expiries |= grants.expiries
            finding.reasons |= attempt.reasons
            finding.denied |= attempt.denied
            finding.clauses |= attempt.clauses
            finding.receipts |= attempt.receipts
            finding.expiries |= attempt.expiries
            finding.obligations.update(instrument["obligations"])

    def _instruments_for(
        self, query: _Query, scope: Mapping[str, Any]
    ) -> tuple[set[str], R | None]:
        """Original terms always apply. Copy spans add restrictions to the same lines."""
        original = query.paths[-1]
        rules = self._rules(scope, original)
        if any(rule["copy_depth"] is not None for rule in rules):
            problem = R.RIGHTS_RULE_AMBIGUOUS if len(rules) > 1 else R.RIGHTS_NO_RULE
            return set(), problem
        spans = [span for span in scope["spans"] if span["path"] in query.paths]
        if any(span["digest"] != query.subject.digest for span in spans):
            return set(), R.RIGHTS_SPAN_STALE
        needs_default = True
        if query.span is not None:
            span = query.span
            spans = [rule for rule in spans if _overlaps(rule, span)]
            original_spans = (rule for rule in spans if rule["path"] == original)
            position = span.start_line
            for rule in sorted(original_spans, key=lambda rule: int(rule["start_line"])):
                if rule["start_line"] > position:
                    break
                position = max(position, rule["end_line"] + 1)
            needs_default = position <= span.end_line
        names = {name for span_rule in spans for name in span_rule["instruments"]}
        if needs_default:
            if len(rules) > 1:
                return set(), R.RIGHTS_RULE_AMBIGUOUS
            if not rules or not rules[0]["instruments"]:
                return set(), R.RIGHTS_NO_RULE
            names.update(rules[0]["instruments"])
        return names, None

    def _instrument(self, instrument: Mapping[str, Any], query: _Query, finding: _Finding) -> None:
        stated = instrument["permits"].get(query.action.value)
        if stated == "DENY":
            finding.refuse(R.RIGHTS_REFUSED)
        elif stated is None:
            finding.reasons.add(R.RIGHTS_NOT_STATED)
        elif not self._confirm(
            "rights_interpretation",
            instrument_subject(instrument),
            query.now,
            finding,
            authority=instrument.get("authority_ref"),
        ):
            finding.reasons.add(R.RIGHTS_NOT_CONFIRMED)

    def _grant_effects(
        self,
        instrument: Mapping[str, Any],
        query: _Query,
        finding: _Finding,
    ) -> set[str]:
        authority = instrument.get("authority_ref")
        effects = set()
        for grant in self._grants_by_holder.get(instrument["holder"], ()):
            if (
                query.subject.digest not in grant["digests"]
                or query.action.value not in grant["actions"]
                or query.audience not in grant["audiences"]
                or query.now < grant["valid_from"]
            ):
                continue
            restrictive = grant.get("effect") == "DENY"
            if not self._grant_matches(grant, instrument, query, restrictive=restrictive):
                finding.reasons.add(R.RIGHTS_GRANT_OUT_OF_SCOPE)
            elif grant["grant_id"] in self._revoked_grants:
                finding.reasons.add(R.RIGHTS_GRANT_REVOKED)
            elif query.now >= grant["expires"]:
                finding.reasons.add(R.RIGHTS_GRANT_EXPIRED)
            elif not authority or grant.get("authority_ref") != authority:
                finding.reasons.add(R.RIGHTS_GRANT_AUTHORITY_UNKNOWN)
                if restrictive:
                    finding.reasons.add(R.RIGHTS_GRANT_REFUSED)
            elif not self._confirm(
                "rights_grant",
                grant_subject(grant),
                query.now,
                finding,
                authority=authority,
            ):
                finding.reasons.add(R.RIGHTS_GRANT_NOT_CONFIRMED)
                if restrictive:
                    # An applicable restriction awaiting confirmation cannot permit the use.
                    finding.reasons.add(R.RIGHTS_GRANT_REFUSED)
            else:
                finding.clauses.add(grant["clause"])
                finding.expiries.add(grant["expires"])
                effects.add(grant.get("effect", "ALLOW"))
        return effects

    def _grant_matches(
        self,
        grant: Mapping[str, Any],
        instrument: Mapping[str, Any],
        query: _Query,
        *,
        restrictive: bool,
    ) -> bool:
        scope = grant.get("source_scope")
        # A legacy digest-only receipt cannot identify the authorization boundary.
        if (
            scope is None
            or grant["instrument_digest"] != self._instrument_digests[instrument["instrument_id"]]
        ):
            return False
        subject = query.subject
        paths = query.paths if restrictive else (subject.path,)
        if (scope["repository"], scope["revision"]) != (
            subject.repository,
            subject.revision,
        ) or scope["path"] not in paths:
            return False
        expected = scope.get("span")
        if expected is None:
            return True
        if restrictive:
            return query.span is None or _overlaps(expected, query.span)
        return query.span is not None and expected == query.span.to_dict()

    def _confirm(
        self,
        kind: str,
        subject: str,
        now: str,
        finding: _Finding,
        *,
        since: str = "",
        authority: str | None = None,
    ) -> bool:
        """Whether a person recorded this decision and it still applies."""
        confirmed = False
        for decision in self._reviews.decisions(subject, now):
            if (
                decision.decision_type == kind
                and decision.subject_digest == subject
                and decision.role == "release_owner"
                and (authority is None or decision.identity_ref == authority)
                and since <= decision.decided_at <= now
                and (decision.expires is None or decision.expires > now)
            ):
                finding.receipts.add(decision.receipt_digest)
                if decision.expires is not None:
                    finding.expiries.add(decision.expires)
                confirmed = True
        return confirmed


def _overlaps(rule: Mapping[str, Any], span: Locator) -> bool:
    return bool(rule["start_line"] <= span.end_line and rule["end_line"] >= span.start_line)


def _by_id(items: Sequence[Mapping[str, Any]], key: str) -> dict[str, Mapping[str, Any]]:
    found = {item[key]: item for item in items}
    if len(found) != len(items):
        raise OcError(R.RIGHTS_POLICY_INVALID, f"{key} is repeated")
    return found
