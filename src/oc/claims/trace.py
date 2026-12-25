"""What is known about a claim at a given time.

Evidence, review, approval, publication and dispute are separate states. None
is derived from another, and ANSWERED needs every check to pass. Publication
and signatures appear in the trace but no check reads them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from oc.claims.graph import ClaimLog, Link, Node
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
from oc.core.errors import Reason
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
    dispute: str = "NONE"
    withheld: bool = False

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
            and (receipt is None or decision.receipt_digest == receipt)
            for decision in self._reviews.decisions(node.digest, as_of)
        )

    def _permission(self, source: Mapping[str, Any], as_of: str) -> Reason | None:
        if self._terms.rights is None:
            return Reason.RIGHTS_UNKNOWN
        decision = self._terms.rights.evaluate(
            SourceRef.from_dict(source),
            None,
            Action.RETRIEVE_LOCAL,
            self._terms.audience,
            as_of,
            self._terms.policy_revision,
        )
        if decision.policy_revision != self._terms.policy_revision:
            return Reason.POLICY_REVISION_MISMATCH
        if decision.result is RightsResult.ALLOW:
            return None
        denied = decision.result is RightsResult.DENY
        return Reason.RIGHTS_DENIED if denied else Reason.RIGHTS_UNKNOWN

    def _status(self, node: Node, as_of: str) -> tuple[str, int, set[R]]:
        """The recorded state of a node, where in the log it was last settled, and any gap."""
        state, settled, codes = "NONE", -1, set[R]()
        for entry in self._log.entries("status", as_of):
            body = entry.body
            if body["target"] != node.digest:
                continue
            if body["state"] == "retracted":
                # Anyone can raise a doubt. Only an editor's decision retracts.
                if node.kind == "evidence" or (
                    body["receipt"]
                    and self._decided(node, "claim_retraction", as_of, body["receipt"])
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
                and self._decided(node, "dispute_resolution", as_of, body["receipt"])
            ):
                state, settled = "NONE", entry.index
                codes.clear()
        return state, settled, codes

    def _usable(self, node: Node, as_of: str) -> bool:
        return self._status(node, as_of)[0] == "NONE"

    def _readable(self, work: _Work, links: Iterable[Link], as_of: str) -> list[Link]:
        """Links from evidence the audience may see. The rest is only noted as withheld."""
        found = []
        for link in links:
            if link.source.kind != "evidence":
                continue
            refusal = self._permission(link.source.body["source"], as_of)
            if refusal is None:
                found.append(link)
            else:
                work.withheld = True
                work.codes["rights"].add(refusal)
        return found

    # Assessment ------------------------------------------------------------

    def _assess(self, node: Node, as_of: str, done: dict[str, _Work]) -> _Work:
        if node.digest in done:
            return done[node.digest]
        work = done[node.digest] = _Work(node)
        claim = node.body
        self._check_sources(work, as_of)
        self._check_time(work, as_of)
        self._check_dispute(work, as_of)

        supports = self._log.into(node, as_of, "supports")
        work.supporting = [link.source for link in self._readable(work, supports, as_of)]
        parents = [link.target for link in self._log.out_of(node, as_of, "derived_from")]
        work.related += [("derived_from", parent) for parent in parents]
        sound = [self._sound(self._assess(parent, as_of, done), as_of) for parent in parents]
        if not all(sound):
            work.codes["joins"].add(R.CLAIMS_ANCESTOR_UNSOUND)

        work.codes["math"] |= check_claim(claim)
        if claim["nature"] == "hypothesis":
            work.codes["experiment"].add(R.CLAIMS_STILL_HYPOTHESIS)
        if any(item["state"] == "violated" for item in claim["assumptions"]):
            work.codes["experiment"].add(R.CLAIMS_ASSUMPTION_VIOLATED)
        for parent in parents:
            self._check_scope(work, parent.body)
        for evidence in work.supporting:
            self._check_evidence(work, evidence, as_of)
        if not work.supporting and not parents:
            for name in ("joins", "math", "experiment"):
                work.codes[name].add(Reason.EVIDENCE_MISSING)

        if work.supporting or not parents:
            self._check_replication(work, as_of)
        elif not all(done[parent.digest].passes("replication") for parent in parents):
            work.codes["replication"].add(R.CLAIMS_NOT_REPRODUCED)
        if not self._decided(node, "scientific_review", as_of):
            work.codes["review"].add(R.CLAIMS_REVIEW_PENDING)
        return work

    def _sound(self, parent: _Work, as_of: str) -> bool:
        current = self._log.current(parent.node.body["claim_id"], as_of)
        return (
            current is parent.node and parent.dispute == "NONE" and parent.passes(*_SUPPORT_CHECKS)
        )

    def _check_sources(self, work: _Work, as_of: str) -> None:
        sources = work.node.body["sources"]
        if not sources:
            work.codes["authority"].add(Reason.EVIDENCE_MISSING)
        for item in sources:
            needed = BASIS_NEEDS_KIND.get(Basis(item["basis"]))
            if needed is not None and item["source"]["kind"] not in needed:
                work.codes["authority"].add(Reason.AUTHORITY_UNPROVEN)
            refusal = self._permission(item["source"], as_of)
            if refusal is not None:
                work.codes["rights"].add(refusal)

    def _check_time(self, work: _Work, as_of: str) -> None:
        claim = work.node.body
        if as_of < claim["valid_from"]:
            work.codes["time"].add(R.CLAIMS_NOT_YET_VALID)
        if as_of >= claim["valid_until"]:
            work.codes["time"].add(Reason.EVIDENCE_STALE)
        for link in self._log.into(work.node, as_of, "supersedes"):
            work.related.append(("supersedes", link.source))
            work.codes["time"].add(R.CLAIMS_SUPERSEDED)

    def _check_dispute(self, work: _Work, as_of: str) -> None:
        state, settled, codes = self._status(work.node, as_of)
        links = self._log.into(work.node, as_of, "contradicts", "disputes")
        work.contradicting = [link.source for link in self._readable(work, links, as_of)]
        for link in links:
            if link.source.kind == "claim":
                work.related.append((link.relation, link.source))
        # An editor settles the objections known at the time. Later ones reopen it.
        if state == "NONE" and any(link.index > settled for link in links):
            state = "DISPUTED"
            codes.add(R.CLAIMS_CONTRADICTED)
        work.dispute = state
        work.codes["joins"] |= codes
        if state == "DISPUTED":
            work.codes["joins"].add(Reason.CLAIM_DISPUTED)
        if state == "RETRACTED":
            work.codes["joins"].add(Reason.CLAIM_WITHDRAWN)

    def _check_scope(self, work: _Work, basis: Mapping[str, Any]) -> None:
        claim, found = work.node.body, work.codes["experiment"]
        if basis["setting"] != claim["setting"]:
            found.add(R.CLAIMS_SETTING_PROMOTED)
        if basis["population_id"] != claim["population_id"]:
            found.add(R.CLAIMS_POPULATION_MISMATCH)

    def _check_evidence(self, work: _Work, evidence: Node, as_of: str) -> None:
        body, found = evidence.body, work.codes["experiment"]
        self._check_scope(work, body)
        if body["source"]["kind"] not in ("evidence_package", "dataset"):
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
        if not check_claim(work.node.body):
            work.codes["math"] |= check_measurement(work.node.body, body)

    def _check_replication(self, work: _Work, as_of: str) -> None:
        found: set[StrEnum] = {R.CLAIMS_NOT_REPRODUCED}
        independent = False
        settled = self._status(work.node, as_of)[1]
        for original in work.supporting:
            links = self._log.into(original, as_of, "reproduces")
            for link in self._readable(work, links, as_of):
                attempt = link.source
                if attempt not in work.reproducing:
                    work.reproducing.append(attempt)
                if attempt.body["finding"] == "negative":
                    # A failed replication is evidence against the claim.
                    if attempt not in work.contradicting:
                        work.contradicting.append(attempt)
                    if link.index > settled:
                        work.codes["joins"] |= {R.CLAIMS_CONTRADICTED, Reason.CLAIM_DISPUTED}
                        if work.dispute == "NONE":
                            work.dispute = "DISPUTED"
                elif self._confirms(work, attempt, as_of):
                    # The same operator, run or package is a replay, whatever its digest.
                    if any(
                        attempt.body[key] == original.body[key]
                        for key in ("operator_ref", "run_id", "package_id")
                    ):
                        found.add(R.CLAIMS_REPRODUCTION_NOT_INDEPENDENT)
                    else:
                        independent = True
        if independent:
            confirmed = self._decided(work.node, "replication_confirmation", as_of)
            found = set() if confirmed else {R.CLAIMS_REPRODUCTION_NOT_CONFIRMED}
        work.codes["replication"] |= found

    def _confirms(self, work: _Work, attempt: Node, as_of: str) -> bool:
        """Whether a second result, on its own, would also support the claim."""
        body, claim = attempt.body, work.node.body
        return (
            self._usable(attempt, as_of)
            and body["controls"] == "passed"
            and body["finding"] == "positive"
            and body["setting"] == claim["setting"]
            and body["population_id"] == claim["population_id"]
            and as_of < body["valid_until"]
            and not check_claim(claim)
            and not check_measurement(claim, body)
        )

    # Results ---------------------------------------------------------------

    def trace(self, claim_id: str, as_of: str) -> dict[str, Any]:
        """Everything known about a claim at `as_of`, as one deterministic document."""
        work = self._assess(self._log.current(claim_id, as_of), as_of, {})
        node = work.node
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
            "claim": dict(node.body),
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
            "supporting": self._evidence(work.supporting, as_of),
            "contradicting": self._evidence(work.contradicting, as_of),
            "reproducing": self._evidence(work.reproducing, as_of),
            "related_claims": [
                {
                    "claim_id": other.body["claim_id"],
                    "revision_digest": other.digest,
                    "relation": relation,
                }
                for relation, other in work.related
            ],
            "withheld": work.withheld,
            "gaps": sorted({code.value for codes in work.codes.values() for code in codes}),
        }
        return body | {"trace_digest": digest_object("claims.trace", body)}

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
        if not work.node.body["sources"]:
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
        for entry in self._log.entries("publication", as_of):
            if entry.body["claim"] == node.digest:
                state = entry.body["state"].upper()
        return state

    def _evidence(self, nodes: Iterable[Node], as_of: str) -> list[dict[str, Any]]:
        shown = list(nodes)
        return [
            {
                "evidence_id": node.body["evidence_id"],
                "evidence_digest": node.digest,
                **{
                    key: node.body[key]
                    for key in (
                        "package_id", "run_id", "result_digest", "setting", "controls", "finding",
                    )
                },
                "usable": self._usable(node, as_of),
                "same_result_as": sorted(
                    other.body["evidence_id"]
                    for other in shown
                    if other is not node
                    and other.body["result_digest"] == node.body["result_digest"]
                ),
            }
            for node in shown
        ]  # fmt: skip

    def contradicting_sources(self, source_digest: str, as_of: str) -> tuple[str, ...]:
        """Digests of sources that speak against any claim this source supports.

        Retrieval uses this so that a result never hides its counter-evidence.
        It is not filtered by rights: the caller has to do that before use.
        """
        parse_time(as_of)
        found: set[str] = set()
        for node in self._log.claims(as_of):
            supports = self._log.into(node, as_of, "supports")
            sources = {link.source.body["source"]["digest"] for link in supports}
            sources |= {item["source"]["digest"] for item in node.body["sources"]}
            if source_digest not in sources:
                continue
            for link in self._log.into(node, as_of, "contradicts", "disputes"):
                if link.source.kind == "evidence":
                    found.add(link.source.body["source"]["digest"])
                else:
                    found |= {i["source"]["digest"] for i in link.source.body["sources"]}
            for original in supports:
                for link in self._log.into(original.source, as_of, "reproduces"):
                    if link.source.body["finding"] == "negative":
                        found.add(link.source.body["source"]["digest"])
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
            ),
            record_source_id=self._record,
        )
