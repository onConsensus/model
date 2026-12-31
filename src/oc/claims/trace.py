"""What is known about a claim at a given time.

Evidence, review, approval, publication and dispute are separate states. None
is derived from another, and ANSWERED needs every check to pass. Publication
and signatures appear in the trace but no check reads them.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import chain
from typing import Any

from oc.claims.graph import ClaimLog, Link, Node, assumption_digest
from oc.claims.numbers import check_claim, check_measurement
from oc.claims.reasons import ClaimsReason as R
from oc.core.canonical import digest_object
from oc.core.contracts import (
    BASIS_NEEDS_KIND,
    SCHEMA_VERSION,
    Basis,
    Decision,
    Locator,
    Outcome,
    SourceRef,
    parse_time,
)
from oc.core.errors import OcError, Reason
from oc.core.interfaces import (
    Action,
    ClaimSupport,
    ClaimView,
    ReviewRegistry,
    RightsEvaluator,
    RightsResult,
)

PRODUCER = "oc.claims.trace"
CHECKS = (
    "schema", "joins", "identity", "authority", "rights", "time", "math", "experiment",
    "replication", "review",
)  # fmt: skip
# An absence is UNKNOWN: more evidence could settle it. Anything else is a FAIL.
_ABSENT: frozenset[StrEnum] = frozenset(
    {
        Reason.EVIDENCE_MISSING,
        Reason.RIGHTS_UNKNOWN,
        R.CLAIMS_ANCESTOR_UNSOUND,
        R.CLAIMS_INFERENCE_UNVERIFIED,
        R.CLAIMS_ASSUMPTION_UNVERIFIED,
        R.CLAIMS_CONTROL_NOT_RUN,
        R.CLAIMS_MEASUREMENT_MISSING,
        R.CLAIMS_NOT_REPRODUCED,
        R.CLAIMS_REPRODUCTION_NOT_CONFIRMED,
        R.CLAIMS_REVIEW_PENDING,
        R.CLAIMS_STILL_HYPOTHESIS,
        R.CLAIMS_UNCERTAINTY_MISSING,
    }
)
_SUPPORT_CHECKS = ("joins", "identity", "authority", "rights", "time", "math", "experiment")
_EVIDENCE_KINDS = frozenset({"evidence_package", "dataset"})
_DECISION_ROLES = {
    "scientific_review": "scientific_reviewer",
    "replication_confirmation": "verifier",
    "editorial_acceptance": "editor",
    "editorial_sole_owner": "editor",
    "claim_retraction": "editor",
    "dispute_resolution": "editor",
}
_NON_EVIDENCE_BASES = {Basis.HUMAN_APPROVED, Basis.READER_VISIBLE}


@dataclass(frozen=True, slots=True)
class Terms:
    """Who asks, and under which policy. Without a policy nothing may be read."""

    rights: RightsEvaluator | None
    policy_revision: str
    audience: str = "operator"


@dataclass(slots=True)
class _Work:
    node: Node
    codes: dict[str, set[StrEnum]] = field(default_factory=lambda: {name: set() for name in CHECKS})
    supporting: list[Node] = field(default_factory=list)
    contradicting: list[Node] = field(default_factory=list)
    reproducing: list[Node] = field(default_factory=list)
    related: list[tuple[str, Node]] = field(default_factory=list)
    evidence_links: list[Link] = field(default_factory=list)
    parents: tuple[Node, ...] = ()
    dispute: str = "NONE"
    withheld: bool = False
    claim_visible: bool = True

    def passes(self, *checks: str) -> bool:
        return not any(self.codes[name] for name in checks)


class ClaimGraph:
    """Reads a claim log together with review decisions and rights."""

    def __init__(self, log: ClaimLog, reviews: ReviewRegistry | None, terms: Terms) -> None:
        self._log = log
        self._reviews = reviews
        self._terms = terms

    # Pieces ----------------------------------------------------------------

    def _decided(self, node: Node, kind: str, as_of: str, receipt: str | None = None) -> bool:
        if self._reviews is None:
            return False
        return any(
            decision.decision_type == kind
            and decision.subject_digest == node.digest
            and decision.role == _DECISION_ROLES[kind]
            and decision.decided_at <= as_of
            and (decision.expires is None or decision.expires > as_of)
            and (receipt is None or decision.receipt_digest == receipt)
            for decision in self._reviews.decisions(node.digest, as_of)
        )

    def _permission(
        self,
        source: Mapping[str, Any],
        as_of: str,
        span: Mapping[str, Any] | None = None,
    ) -> Reason | None:
        if self._terms.rights is None:
            return Reason.RIGHTS_UNKNOWN
        decision = self._terms.rights.evaluate(
            SourceRef.from_dict(dict(source)),
            Locator.from_dict(span) if span is not None else None,
            Action.RETRIEVE_LOCAL,
            self._terms.audience,
            as_of,
            self._terms.policy_revision,
        )
        if decision.policy_revision != self._terms.policy_revision:
            return Reason.POLICY_REVISION_MISMATCH
        if decision.result is RightsResult.ALLOW:
            return Reason.RIGHTS_UNKNOWN if decision.expires and decision.expires <= as_of else None
        denied = decision.result is RightsResult.DENY
        return Reason.RIGHTS_DENIED if denied else Reason.RIGHTS_UNKNOWN

    def _status(self, node: Node, as_of: str) -> tuple[str, int, set[R]]:
        """The recorded state of a node, where in the log it was last settled, and any gap."""
        state, settled, codes = "NONE", -1, set[R]()
        versions = self._log.lineage(node) if node.kind == "claim" else (node,)
        subjects = {revision.digest: revision for revision in versions}
        events = sorted(
            chain.from_iterable(self._log.statuses(revision, as_of) for revision in versions),
            key=lambda entry: entry.index,
        )
        for entry in events:
            body = entry.body
            target = subjects[body["target"]]
            if body["state"] == "retracted":
                if target.kind == "evidence" or (
                    body["receipt"]
                    and self._decided(target, "claim_retraction", entry.at, body["receipt"])
                ):
                    state = "RETRACTED"
                elif state != "RETRACTED":
                    state = "DISPUTED"
                    codes.add(R.CLAIMS_RETRACTION_NOT_CONFIRMED)
            elif body["state"] == "disputed" and state != "RETRACTED":
                state = "DISPUTED"
            elif (
                body["state"] == "resolved"
                and state != "RETRACTED"
                and body["receipt"]
                and (target.kind == "evidence" or self._log.in_force_at(target, entry.index))
                and self._decided(target, "dispute_resolution", entry.at, body["receipt"])
            ):
                state, settled = "NONE", entry.index
                codes.clear()
        if state == "RETRACTED":
            codes.discard(R.CLAIMS_RETRACTION_NOT_CONFIRMED)
        return state, settled, codes

    def _usable(self, node: Node, as_of: str) -> bool:
        return self._status(node, as_of)[0] == "NONE"

    def _readable(self, work: _Work, links: Iterable[Link], as_of: str) -> list[Link]:
        """Links from evidence the audience may see. The rest is only noted as withheld."""
        found = []
        for link in links:
            if link.source.kind != "evidence":
                continue
            refusal = self._permission(
                link.source.data["source"],
                as_of,
                link.source.data.get("locator"),
            )
            if refusal is None:
                found.append(link)
            else:
                work.withheld = True
                work.codes["rights"].add(refusal)
        return found

    # Assessment ------------------------------------------------------------

    def _assess(self, node: Node, as_of: str) -> dict[str, _Work]:
        """Assess the dependency graph in postorder without a recursion limit."""
        done: dict[str, _Work] = {}
        pending: list[tuple[Node, tuple[Node, ...] | None]] = [(node, None)]
        while pending:
            current, parents = pending.pop()
            if current.digest in done:
                continue
            if parents is None:
                parents = tuple(
                    link.target for link in self._log.out_of(current, as_of, "derived_from")
                )
                pending.append((current, parents))
                pending.extend(
                    (parent, None) for parent in reversed(parents) if parent.digest not in done
                )
            else:
                work = _Work(current, parents=parents)
                self._evaluate(work, as_of, done)
                done[current.digest] = work
        return done

    def _evaluate(self, work: _Work, as_of: str, done: Mapping[str, _Work]) -> None:
        node, parents = work.node, work.parents
        claim = node.data
        self._check_sources(work, as_of)
        self._check_time(work, as_of)
        self._check_dispute(work, as_of)

        supports = self._log.into(node, as_of, "supports")
        readable = self._readable(work, supports, as_of)
        work.evidence_links.extend(readable)
        work.supporting = _unique(link.source for link in readable)
        work.related.extend(("derived_from", parent) for parent in parents)
        if not all(self._sound(done[parent.digest], as_of) for parent in parents):
            work.codes["joins"].add(R.CLAIMS_ANCESTOR_UNSOUND)

        math_faults = check_claim(claim)
        work.codes["math"].update(math_faults)
        if claim["nature"] == "hypothesis":
            work.codes["experiment"].add(R.CLAIMS_STILL_HYPOTHESIS)
        if any(item["state"] == "violated" for item in claim["assumptions"]):
            work.codes["experiment"].add(R.CLAIMS_ASSUMPTION_VIOLATED)
        if any(item["state"] == "stated" for item in claim["assumptions"]):
            work.codes["experiment"].add(R.CLAIMS_ASSUMPTION_UNVERIFIED)
        for parent in parents:
            self._check_scope(work, parent.data)
            self._check_premises(work, parent.data)
        if (
            parents
            and not work.supporting
            and any(
                claim[key] != parent.data[key]
                for parent in parents
                for key in ("subject", "predicate", "object", "qualifier")
            )
        ):
            work.codes["joins"].add(R.CLAIMS_INFERENCE_UNVERIFIED)
        for evidence in work.supporting:
            self._check_evidence(work, evidence, as_of, math_faults)
        if not work.supporting and not parents:
            for name in ("joins", "math", "experiment"):
                work.codes[name].add(Reason.EVIDENCE_MISSING)

        if work.supporting or not parents:
            self._check_replication(work, as_of, math_faults)
        elif not all(done[parent.digest].passes("replication") for parent in parents):
            work.codes["replication"].add(R.CLAIMS_NOT_REPRODUCED)
        if not self._decided(node, "scientific_review", as_of):
            work.codes["review"].add(R.CLAIMS_REVIEW_PENDING)
        if work.dispute == "DISPUTED":
            work.codes["joins"].add(Reason.CLAIM_DISPUTED)
        elif work.dispute == "RETRACTED":
            work.codes["joins"].add(Reason.CLAIM_WITHDRAWN)

    def _sound(self, parent: _Work, as_of: str) -> bool:
        current = self._log.current(parent.node.data["claim_id"], as_of)
        return (
            current is parent.node and parent.dispute == "NONE" and parent.passes(*_SUPPORT_CHECKS)
        )

    def _claim_permissions(self, node: Node, as_of: str) -> set[Reason]:
        return (
            {
                reason
                for item in node.data["sources"]
                if (reason := self._permission(item["source"], as_of, item["locator"])) is not None
            }
            if node.data["sources"]
            else {Reason.RIGHTS_UNKNOWN}
        )

    def _check_sources(self, work: _Work, as_of: str) -> None:
        sources = tuple(
            item for item in work.node.data["sources"] if item["basis"] not in _NON_EVIDENCE_BASES
        )
        if not sources:
            work.codes["authority"].add(Reason.EVIDENCE_MISSING)
        for item in sources:
            needed = BASIS_NEEDS_KIND.get(Basis(item["basis"]))
            if needed is not None and item["source"]["kind"] not in needed:
                work.codes["authority"].add(Reason.AUTHORITY_UNPROVEN)
        refusals = self._claim_permissions(work.node, as_of)
        work.claim_visible = not refusals
        work.withheld |= bool(refusals)
        work.codes["rights"].update(refusals)

    def _check_time(self, work: _Work, as_of: str) -> None:
        claim = work.node.data
        if as_of < claim["valid_from"]:
            work.codes["time"].add(R.CLAIMS_NOT_YET_VALID)
        if as_of >= claim["valid_until"]:
            work.codes["time"].add(Reason.EVIDENCE_STALE)
        if self._log.current(claim["claim_id"], as_of).digest != work.node.digest:
            work.codes["time"].add(R.CLAIMS_SUPERSEDED)
        for link in self._log.into(work.node, as_of, "supersedes"):
            work.related.append(("supersedes", link.source))
            work.codes["time"].add(R.CLAIMS_SUPERSEDED)

    def _objections(self, node: Node, as_of: str) -> Iterable[tuple[Link, int]]:
        original_supports: dict[str, Link] = {}
        for revision in self._log.lineage(node):
            for link in self._log.into(revision, as_of, "contradicts", "disputes"):
                yield link, link.index
            for support in self._log.into(revision, as_of, "supports", first_assertion=True):
                original_supports.setdefault(support.source.digest, support)
        for support in original_supports.values():
            for attempt in self._log.into(support.source, as_of, "reproduces"):
                if attempt.source.data["finding"] == "negative":
                    yield attempt, max(support.index, attempt.index)

    def _check_dispute(self, work: _Work, as_of: str) -> None:
        state, settled, codes = self._status(work.node, as_of)
        objections = tuple(self._objections(work.node, as_of))
        # Count objections before filtering disclosures. A hidden negative result still matters.
        if state == "NONE" and any(position > settled for _, position in objections):
            state = "DISPUTED"
            codes.add(R.CLAIMS_CONTRADICTED)
        links = tuple(link for link, _ in objections)
        readable = self._readable(work, links, as_of)
        work.evidence_links.extend(readable)
        work.contradicting = _unique(link.source for link in readable)
        work.related.extend(
            (link.relation, link.source) for link in links if link.source.kind == "claim"
        )
        work.dispute = state
        work.codes["joins"].update(codes)

    def _check_scope(self, work: _Work, basis: Mapping[str, Any]) -> None:
        claim, found = work.node.data, work.codes["experiment"]
        if basis["setting"] != claim["setting"]:
            found.add(R.CLAIMS_SETTING_PROMOTED)
        if basis["population_id"] != claim["population_id"]:
            found.add(R.CLAIMS_POPULATION_MISMATCH)

    @staticmethod
    def _check_premises(work: _Work, parent: Mapping[str, Any]) -> None:
        assumptions = {
            item["assumption_id"]: item["statement"] for item in work.node.data["assumptions"]
        }
        if any(
            assumptions.get(item["assumption_id"]) != item["statement"]
            for item in parent["assumptions"]
        ):
            work.codes["joins"].add(R.CLAIMS_PREMISE_CHANGED)

    @staticmethod
    def _assumptions_covered(claim: Mapping[str, Any], evidence: Mapping[str, Any]) -> bool:
        tested = {
            assumption_digest(item) for item in claim["assumptions"] if item["state"] == "tested"
        }
        return tested.issubset(evidence.get("assumptions_tested", ()))

    def _check_evidence(
        self,
        work: _Work,
        evidence: Node,
        as_of: str,
        math_faults: set[R],
    ) -> None:
        body, found = evidence.data, work.codes["experiment"]
        self._check_scope(work, body)
        if body["source"]["kind"] not in _EVIDENCE_KINDS:
            work.codes["authority"].add(Reason.AUTHORITY_UNPROVEN)
        if not self._usable(evidence, as_of):
            found.add(R.CLAIMS_EVIDENCE_UNSOUND)
        if as_of >= body["valid_until"]:
            work.codes["time"].add(Reason.EVIDENCE_STALE)
        if body["controls"] == "failed":
            found.add(R.CLAIMS_CONTROL_FAILED)
        elif body["controls"] == "not_run":
            found.add(R.CLAIMS_CONTROL_NOT_RUN)
        if body["finding"] != "positive":
            found.add(R.CLAIMS_FINDING_NOT_POSITIVE)
        if not self._assumptions_covered(work.node.data, body):
            found.add(R.CLAIMS_ASSUMPTION_UNVERIFIED)
        if not math_faults:
            work.codes["math"].update(check_measurement(work.node.data, body))

    def _check_replication(self, work: _Work, as_of: str, math_faults: set[R]) -> None:
        found: set[StrEnum] = {R.CLAIMS_NOT_REPRODUCED}
        independent = False
        for original in work.supporting:
            links = self._log.into(original, as_of, "reproduces")
            for link in self._readable(work, links, as_of):
                work.evidence_links.append(link)
                attempt = link.source
                if attempt not in work.reproducing:
                    work.reproducing.append(attempt)
                if attempt.data["finding"] != "positive":
                    continue
                if attempt.data["source"]["kind"] not in _EVIDENCE_KINDS:
                    found.add(R.CLAIMS_REPRODUCTION_SOURCE_INVALID)
                elif not math_faults and self._confirms(work, attempt, as_of):
                    same_source = (
                        attempt.data["source"]["digest"] == original.data["source"]["digest"]
                    )
                    if same_source or any(
                        attempt.data[key] == original.data[key]
                        for key in ("operator_ref", "run_id", "package_id")
                    ):
                        found.add(R.CLAIMS_REPRODUCTION_NOT_INDEPENDENT)
                    else:
                        independent = True
        if independent:
            confirmed = self._decided(work.node, "replication_confirmation", as_of)
            found = set() if confirmed else {R.CLAIMS_REPRODUCTION_NOT_CONFIRMED}
        work.codes["replication"].update(found)

    def _confirms(self, work: _Work, attempt: Node, as_of: str) -> bool:
        """Whether a second result, on its own, would also support the claim."""
        body, claim = attempt.data, work.node.data
        return (
            self._usable(attempt, as_of)
            and body["controls"] == "passed"
            and body["setting"] == claim["setting"]
            and body["population_id"] == claim["population_id"]
            and as_of < body["valid_until"]
            and self._assumptions_covered(claim, body)
            and not check_measurement(claim, body)
        )

    # Results ---------------------------------------------------------------

    def trace(
        self,
        claim_id: str,
        as_of: str,
        *,
        revision_digest: str | None = None,
    ) -> dict[str, Any]:
        """Everything known about a claim at `as_of`, as one deterministic document."""
        node = (
            self._log.current(claim_id, as_of)
            if revision_digest is None
            else self._log.revision(claim_id, revision_digest, as_of)
        )
        assessed = self._assess(node, as_of)
        work = assessed[node.digest]
        related = {}
        for relation, other in work.related:
            if self._claim_permissions(other, as_of):
                work.withheld = True
            else:
                related[relation, other.digest] = other
        dependencies = self._dependencies(work, assessed)
        evidence_links = self._evidence_paths(work, as_of)
        equal_results: dict[str, set[str]] = defaultdict(set)
        for item in chain(work.supporting, work.contradicting, work.reproducing):
            equal_results[item.data["result_digest"]].add(item.data["evidence_id"])
        if work.dispute == "RETRACTED":
            outcome = "retracted"
        elif work.dispute == "DISPUTED":
            outcome = "disputed"
        else:
            outcome = "supported" if work.passes(*CHECKS) else "insufficient_evidence"
        body = {
            "schema_version": SCHEMA_VERSION,
            "claim_id": claim_id,
            "as_of": as_of,
            "revision_digest": node.digest,
            "claim": node.to_dict() if work.claim_visible else None,
            "status": "ANSWERED" if outcome == "supported" else "NO_DECISION",
            "outcome": outcome,
            "states": {
                "evidence": self._evidence_state(work),
                "review": "REVIEWED"
                if self._decided(node, "scientific_review", as_of)
                else "UNREVIEWED",
                "approval": self._approval(node, as_of),
                "publication": self._publication(node, as_of),
                "dispute": work.dispute,
            },
            "checks": [self._decision(work, name, as_of).to_dict() for name in CHECKS],
            "supporting": self._evidence(work.supporting, as_of, equal_results)
            if work.claim_visible
            else [],
            "contradicting": self._evidence(work.contradicting, as_of, equal_results)
            if work.claim_visible
            else [],
            "reproducing": self._evidence(work.reproducing, as_of, equal_results)
            if work.claim_visible
            else [],
            "evidence_links": evidence_links if work.claim_visible else [],
            "related_claims": [
                {
                    "claim_id": other.data["claim_id"],
                    "revision_digest": other.digest,
                    "relation": relation,
                }
                for (relation, _), other in related.items()
                if work.claim_visible
            ],
            "dependencies": dependencies if work.claim_visible else [],
            "withheld": work.withheld,
            "gaps": sorted({code.value for codes in work.codes.values() for code in codes}),
        }
        return body | {"trace_digest": digest_object("claims.trace", body)}

    @staticmethod
    def _dependencies(work: _Work, assessed: Mapping[str, _Work]) -> list[dict[str, Any]]:
        found = []
        pending, seen = list(reversed(work.parents)), set()
        while pending:
            node = pending.pop()
            if node.digest in seen:
                continue
            seen.add(node.digest)
            premise = assessed[node.digest]
            if not premise.claim_visible:
                work.withheld = True
                continue
            found.append(
                {
                    "claim_id": node.data["claim_id"],
                    "revision_digest": node.digest,
                    "depends_on": sorted(
                        p.digest for p in premise.parents if assessed[p.digest].claim_visible
                    ),
                    "gaps": sorted(
                        {code.value for codes in premise.codes.values() for code in codes}
                    ),
                }
            )
            pending.extend(reversed(premise.parents))
        return found

    def _decision(self, work: _Work, name: str, as_of: str) -> Decision:
        codes = work.codes[name]
        outcome = Outcome.PASS
        if codes:
            outcome = Outcome.UNKNOWN if codes <= _ABSENT else Outcome.FAIL
        return Decision(
            check=f"claim-{name}",
            subject_digest=work.node.digest,
            policy_revision=self._terms.policy_revision,
            as_of=as_of,
            outcome=outcome,
            reason_codes=tuple(sorted(code.value for code in codes)),
            decided_by=PRODUCER,
        )

    def _evidence_state(self, work: _Work) -> str:
        if not work.node.data["sources"]:
            return "PROPOSED"
        if work.dispute != "NONE" or not work.passes(*_SUPPORT_CHECKS):
            return "SOURCED"
        return "REPRODUCED" if work.passes("replication") else "SUPPORTED"

    def _approval(self, node: Node, as_of: str) -> str:
        if self._decided(node, "editorial_acceptance", as_of):
            return "EDITOR"
        return "SOLE_OWNER" if self._decided(node, "editorial_sole_owner", as_of) else "NONE"

    def _publication(self, node: Node, as_of: str) -> str:
        state = "UNPUBLISHED"
        for entry in self._log.publications(node, as_of):
            refusal = self._permission(entry.body["source"], as_of)
            state = "UNVERIFIED" if refusal is not None else entry.body["state"].upper()
        return state

    def _evidence_paths(self, work: _Work, as_of: str) -> list[dict[str, str]]:
        found = {}
        for link in work.evidence_links:
            if link.target.kind == "claim":
                visible = not self._claim_permissions(link.target, as_of)
            else:
                visible = (
                    self._permission(
                        link.target.data["source"],
                        as_of,
                        link.target.data.get("locator"),
                    )
                    is None
                )
            if visible:
                key = (link.relation, link.source.digest, link.target.digest)
                found[key] = {"relation": key[0], "source": key[1], "target": key[2]}
            else:
                work.withheld = True
        return [found[key] for key in sorted(found)]

    def _evidence(
        self,
        nodes: Iterable[Node],
        as_of: str,
        equal_results: Mapping[str, set[str]],
    ) -> list[dict[str, Any]]:
        return [
            {
                "evidence_id": node.data["evidence_id"],
                "evidence_digest": node.digest,
                **{
                    key: node.data[key]
                    for key in (
                        "package_id", "run_id", "result_digest", "setting", "controls", "finding",
                    )
                },
                "usable": self._usable(node, as_of) and as_of < node.data["valid_until"],
                "source": dict(node.data["source"]),
                "locator": dict(locator) if (locator := node.data.get("locator")) else None,
                "same_result_as": sorted(
                    equal_results[node.data["result_digest"]] - {node.data["evidence_id"]}
                ),
            }
            for node in nodes
        ]  # fmt: skip

    def contradicting_sources(self, source_digest: str, as_of: str) -> tuple[str, ...]:
        """Digests of sources that speak against any claim this source supports.

        Retrieval uses this so that a result never hides its counter-evidence.
        It is not filtered by rights: the caller has to do that before use.
        """
        parse_time(as_of)
        found: set[str] = set()
        for node in self._log.claims(as_of):
            sources: set[str] = set()
            for revision in self._log.lineage(node):
                sources.update(item["source"]["digest"] for item in revision.data["sources"])
                sources.update(
                    link.source.data["source"]["digest"]
                    for link in self._log.into(revision, as_of, "supports")
                )
            if source_digest not in sources:
                continue
            for link, _ in self._objections(node, as_of):
                if link.source.kind == "evidence":
                    found.add(link.source.data["source"]["digest"])
                else:
                    found.update(item["source"]["digest"] for item in link.source.data["sources"])
        return tuple(sorted(found - {source_digest}))


class RecordedClaims:
    """Implements `oc.core.interfaces.ClaimStore` for one listed claim record.

    `active` means only that a claim is neither disputed nor withdrawn. Whether
    it is supported, reviewed or reproduced is in the trace.
    """

    def __init__(self, graph: ClaimGraph, record_source_id: str) -> None:
        self._graph = graph
        self._record = record_source_id

    def claim(self, claim_id: str, as_of: str) -> ClaimView:
        trace = self._graph.trace(claim_id, as_of)
        claim = trace["claim"]
        if claim is None:
            code = (
                Reason.RIGHTS_DENIED
                if Reason.RIGHTS_DENIED in trace["gaps"]
                else Reason.RIGHTS_UNKNOWN
            )
            raise OcError(code, "the policy does not allow access to the claim")
        state = {"NONE": "active", "DISPUTED": "disputed", "RETRACTED": "withdrawn"}[
            trace["states"]["dispute"]
        ]
        if R.CLAIMS_SUPERSEDED.value in trace["gaps"]:
            state = "withdrawn"
        return ClaimView(
            claim_id=claim_id,
            statement=claim["statement"],
            state=state,
            valid_until=claim["valid_until"],
            support=tuple(
                ClaimSupport(
                    item["basis"], item["source"]["source_id"], Locator.from_dict(item["locator"])
                )
                for item in claim["sources"]
                if item["basis"] not in _NON_EVIDENCE_BASES
            ),
            record_source_id=self._record,
        )


def _unique(nodes: Iterable[Node]) -> list[Node]:
    return list({node.digest: node for node in nodes}.values())
