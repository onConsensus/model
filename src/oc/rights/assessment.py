"""Conservative use decisions and invalidation plans for declared lineage."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import Locator, SourceRef, parse_time
from oc.core.errors import OcError
from oc.core.interfaces import Action, RightsResult
from oc.core.schema import validate
from oc.rights.lineage import descendants
from oc.rights.policy import Evaluation, RightsPolicy
from oc.rights.reasons import RightsReason as R

_ROOT = "v1/rights/"


@dataclass(frozen=True, slots=True)
class Lineage:
    sources: dict[str, list[tuple[SourceRef, Locator | None]]]
    parents: dict[str, frozenset[str]]
    digest: str

    @classmethod
    def from_dict(cls, document: Any) -> Lineage:
        validate(document, _ROOT + "lineage.schema.json")
        sources: dict[str, list[tuple[SourceRef, Locator | None]]] = defaultdict(list)
        for item in document["sources"]:
            source = SourceRef.from_dict(item["source"])
            span = Locator.from_dict(item["span"]) if item["span"] is not None else None
            sources[source.digest].append((source, span))
        parents = {}
        for item in document["artifacts"]:
            key = item["digest"]
            if key in parents:
                raise OcError(R.RIGHTS_POLICY_INVALID, "duplicate artifact lineage")
            parents[key] = frozenset(item["inputs"])
        ordered_sources = sorted(
            document["sources"], key=lambda item: digest_object("rights.lineage_source", item)
        )
        normalized = {
            "schema_version": "1.0",
            "sources": ordered_sources,
            "artifacts": [
                {"digest": key, "inputs": sorted(parents[key])} for key in sorted(parents)
            ],
        }
        return cls(dict(sources), parents, digest_object("rights.lineage", normalized))


def evaluate_derived(policy: RightsPolicy, query: Any) -> dict[str, Any]:
    """Require explicit allowance for the same action on every backing source and span."""
    validate(query, _ROOT + "derived_query.schema.json")
    lineage = Lineage.from_dict(query["lineage"])
    target, at = query["artifact_digest"], query["as_of"]
    parse_time(at)
    seen: set[str] = set()
    missing: set[str] = {target} if target not in lineage.parents else set()
    reasons: set[str] = set()
    components: dict[str, Evaluation] = {}
    action = Action(query["action"])
    pending = deque([target])
    graph: TopologicalSorter[str] = TopologicalSorter()
    while pending:
        digest = pending.popleft()
        if digest in seen:
            continue
        seen.add(digest)
        parents = lineage.parents.get(digest, frozenset())
        sources = lineage.sources.get(digest, ())
        graph.add(digest, *parents)
        pending.extend(sorted(parents))
        if not parents and not sources:
            missing.add(digest)
        for source, span in sources:
            entry = policy.explain(
                source,
                span,
                action,
                query["audience"],
                at,
                query["policy_revision"],
            )
            components[entry.digest] = entry
    if missing:
        reasons.add(R.RIGHTS_LINEAGE_MISSING.value)
    try:
        graph.prepare()
    except CycleError:
        reasons.add(R.RIGHTS_LINEAGE_CYCLE.value)
    values = tuple(components[key] for key in sorted(components))
    states = {item.result for item in values}
    reasons.update(reason.value for item in values for reason in item.reasons)
    result = (
        RightsResult.DENY
        if RightsResult.DENY in states
        else (
            RightsResult.ALLOW
            if states == {RightsResult.ALLOW} and not reasons
            else RightsResult.UNKNOWN
        )
    )
    expiries = [item.expires for item in values if item.expires]
    body = {
        "schema_version": "1.0",
        "artifact_digest": target,
        "lineage_digest": lineage.digest,
        "policy_revision": policy.revision,
        "action": query["action"],
        "audience": query["audience"],
        "as_of": at,
        "result": result.value,
        "missing": sorted(missing),
        "reason_codes": sorted(reasons),
        "components": [item.to_dict() for item in values],
        "obligations": sorted({obligation for item in values for obligation in item.obligations})
        if result is RightsResult.ALLOW
        else [],
        "expires": min(expiries, default=None) if result is RightsResult.ALLOW else None,
    }
    answer = body | {"decision_digest": digest_object("rights.derived_evaluation", body)}
    validate(answer, _ROOT + "derived_evaluation.schema.json")
    return answer


def invalidation_plan(policy: RightsPolicy, document: Any) -> dict[str, Any]:
    """Separate unconditional purge roots from revoked grant sources requiring re-evaluation."""
    lineage = Lineage.from_dict(document)
    roots = policy.withdrawn_digests(
        source for entries in lineage.sources.values() for source, _ in entries
    )
    purge = roots | descendants(lineage.parents, roots)
    recheck_roots = policy.revoked_grant_digests()
    recheck = (recheck_roots | descendants(lineage.parents, recheck_roots)) - purge
    body = {
        "schema_version": "1.0",
        "policy_revision": policy.revision,
        "lineage_digest": lineage.digest,
        "withdrawn_roots": sorted(roots),
        "purge": sorted(purge),
        "recheck": sorted(recheck),
    }
    answer = body | {"plan_digest": digest_object("rights.invalidation", body)}
    validate(answer, _ROOT + "invalidation.schema.json")
    return answer
