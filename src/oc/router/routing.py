"""Choose where one step of a task may run.

The order is fixed: people keep their decisions, exact tools come next, then
qualified local models, then a hosted model the task has specific permission to
use. If nothing is eligible the router abstains. Cards are filtered before they
are ranked, so a good score can never make up for a failed requirement.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import SCHEMA_VERSION, Task, check_version, parse_time
from oc.core.interfaces import Action, ReviewRegistry, RightsEvaluator, RightsResult
from oc.core.schema import validate
from oc.router.reasons import RouterReason as R
from oc.router.registry import ModelCard, Registry, is_qualified
from oc.router.roles import CAPABILITIES, OPERATIONS, ROLES, Mode, Operation

AUDIENCE = "operator"
HOSTED_DECISION = "hosted_transfer"
_SENSITIVITY = ("public", "internal", "restricted")


@dataclass(frozen=True, slots=True)
class Context:
    """Everything a routing decision depends on."""

    task: Task
    request: dict[str, Any]
    environment: dict[str, Any]
    registry: Registry
    rights: RightsEvaluator
    reviews: ReviewRegistry
    tools: Collection[str]


def _rights_allow(context: Context, action: Action) -> bool:
    task = context.task
    for source in task.source_refs:
        decision = context.rights.evaluate(
            source, None, action, AUDIENCE, task.as_of, task.policy_revision
        )
        if decision.result is not RightsResult.ALLOW:
            return False
        if decision.policy_revision != task.policy_revision:
            return False
    return True


def _hosted_permitted(context: Context, card: ModelCard) -> bool:
    """A person permitted this task to be sent to this model."""
    permission = context.request["hosted_permission"]
    task = context.task
    if (
        permission is None
        or permission["task_digest"] != task.digest
        or permission["card_id"] != card.id
    ):
        return False
    subject = hosted_permission_subject(task.digest, card)
    now = parse_time(task.as_of)
    return any(
        decision.receipt_digest == permission["decision_digest"]
        and decision.subject_digest == subject
        and decision.decision_type == HOSTED_DECISION
        and parse_time(decision.decided_at) <= now
        and (decision.expires is None or parse_time(decision.expires) > now)
        for decision in context.reviews.decisions(subject, task.as_of)
    )


def hosted_permission_subject(task_digest: str, card: ModelCard) -> str:
    """The digest a human hosted-transfer decision has to name."""
    return digest_object("hosted_transfer", {"task": task_digest, "card": card.digest})


def _refusals(context: Context, operation: Operation, card: ModelCard) -> list[str]:
    """Every reason this card cannot be used. Empty means eligible."""
    task, request, environment, data = (
        context.task, context.request, context.environment, card.data,
    )  # fmt: skip
    codes: set[str] = set()

    def need(holds: bool, code: R) -> None:
        if not holds:
            codes.add(code.value)

    need(data["state"] == "active", R.ROUTER_CARD_INACTIVE)
    need(parse_time(data["valid_until"]) > parse_time(task.as_of), R.ROUTER_CARD_STALE)
    need(not card.missing_facts() and data["kind"] == "generate", R.ROUTER_CARD_INCOMPLETE)
    need(
        is_qualified(
            card,
            role=operation.role,
            operation=operation.id,
            complexity=request["complexity"],
            reviews=context.reviews,
            as_of=task.as_of,
        ),
        R.ROUTER_UNQUALIFIED,
    )
    needed = operation.capabilities | set(request["required_capabilities"])
    need(needed <= set(data["capabilities"]), R.ROUTER_CAPABILITY_MISSING)
    need(set(request["modalities"]) <= set(data["input_modalities"]), R.ROUTER_MODALITY_UNSUPPORTED)
    need(card.family not in request["exclude_families"], R.ROUTER_CORRELATED_REVIEWER)

    tokens_in, tokens_out = request["input_tokens"], request["output_tokens"]
    need(
        tokens_in + tokens_out <= (data["context_tokens"] or 0)
        and tokens_out <= (data["max_output_tokens"] or 0),
        R.ROUTER_CONTEXT_EXCEEDED,
    )

    # The most sensitive source decides for the whole task.
    sensitivity = max((s.sensitivity for s in task.source_refs), key=_SENSITIVITY.index)
    need(sensitivity in data["allowed_sensitivity"], R.ROUTER_SENSITIVITY_BLOCKED)
    need(_rights_allow(context, Action.RETRIEVE_LOCAL), R.ROUTER_RIGHTS_BLOCKED)
    need(data["runtime"] in environment["runtimes"], R.ROUTER_RUNTIME_UNAVAILABLE)
    if card.hosted:
        need(not environment["offline"], R.ROUTER_OFFLINE)
        need(_rights_allow(context, Action.TRANSFER_HOSTED), R.ROUTER_RIGHTS_BLOCKED)
        need(_hosted_permitted(context, card), R.ROUTER_HOSTED_NOT_PERMITTED)
    else:
        need(card.id in environment["installed_cards"], R.ROUTER_NOT_INSTALLED)
        memory, available = data["memory_bytes"]["value"], environment["available_memory_bytes"]
        need(
            memory is not None and available is not None and memory <= available,
            R.ROUTER_MEMORY_EXCEEDED,
        )

    latency = data["p95_latency_ms"]["value"]
    need(latency is not None and latency <= task.budget.max_wall_ms, R.ROUTER_LATENCY_EXCEEDED)
    cost = card.cost_microusd(tokens_in, tokens_out)
    need(
        cost is not None
        and cost <= task.budget.max_cost_microusd
        and tokens_in + tokens_out <= task.budget.max_tokens
        and task.budget.max_tool_calls >= 1,
        R.ROUTER_BUDGET_EXCEEDED,
    )
    return sorted(codes)


def _rank(context: Context, card: ModelCard) -> tuple[Any, ...]:
    """Local first, then the least costly in money, memory and time.

    Every candidate here is already qualified for the complexity, so a larger
    model has no advantage. The ID makes the order total.
    """
    request = context.request
    return (
        card.hosted,
        card.cost_microusd(request["input_tokens"], request["output_tokens"]),
        card.data["memory_bytes"]["value"] or 0,
        card.data["p95_latency_ms"]["value"],
        card.id,
    )


def route(
    task: Task,
    request: Any,
    environment: Any,
    registry: Registry,
    *,
    rights: RightsEvaluator,
    reviews: ReviewRegistry,
    tools: Collection[str],
) -> dict[str, Any]:
    """Return a route document. The same inputs always give the same bytes."""
    for name, document in (("request", request), ("environment", environment)):
        check_version(document)
        validate(document, f"v1/router/{name}.schema.json")
    context = Context(task, request, environment, registry, rights, reviews, tools)
    operation = OPERATIONS.get(request["operation"])
    considered: list[dict[str, Any]] = []
    kind, tool, chosen, code = "ABSTAIN", None, None, R.ROUTER_NO_ELIGIBLE_ROUTE

    if operation is None:
        code = R.ROUTER_UNKNOWN_OPERATION
    elif operation.mode is Mode.HUMAN:
        code = R.ROUTER_HUMAN_DECISION
    elif not set(request["required_capabilities"]) <= CAPABILITIES:
        code = R.ROUTER_UNKNOWN_CAPABILITY
    elif (
        operation.tool not in ROLES[operation.role].tools
        or operation.tool not in task.requested_tools
    ):
        code = R.ROUTER_TOOL_BLOCKED
    elif operation.tool not in tools:
        # An exact operation never falls back to a model that would guess.
        code = R.ROUTER_TOOL_UNAVAILABLE
    elif operation.mode is Mode.EXACT:
        kind, tool, code = "DETERMINISTIC", operation.tool, R.ROUTER_EXACT_TOOL
    else:
        eligible: list[ModelCard] = []
        for card in registry.cards:
            codes = _refusals(context, operation, card)
            considered.append({"card_id": card.id, "eligible": not codes, "reason_codes": codes})
            if not codes:
                eligible.append(card)
        if eligible:
            chosen = min(eligible, key=lambda card: _rank(context, card))
            kind, tool = "MODEL", operation.tool
            code = R.ROUTER_HOSTED_PERMITTED if chosen.hosted else R.ROUTER_LOCAL_PREFERRED

    body = {
        "schema_version": SCHEMA_VERSION,
        "task_digest": task.digest,
        "request_digest": digest_object("route_request", request),
        "registry_digest": registry.digest,
        "environment_digest": digest_object("route_environment", environment),
        "policy_revision": task.policy_revision,
        "as_of": task.as_of,
        "kind": kind,
        "operation": request["operation"],
        "role": operation.role if operation else None,
        "tool": tool,
        "card_id": chosen.id if chosen else None,
        "card_digest": chosen.digest if chosen else None,
        "reason_codes": [code.value],
        "considered": considered,
        "grants_approval": False,
    }
    result = body | {"route_digest": digest_object("route", body)}
    validate(result, "v1/router/route.schema.json")
    return result


def route_event(route_document: dict[str, Any]) -> dict[str, Any]:
    """The telemetry form of a route: digests, codes and counts, never content."""
    return {
        "event": "route",
        "route_digest": route_document["route_digest"],
        "kind": route_document["kind"],
        "operation": route_document["operation"]
        if route_document["operation"] in OPERATIONS
        else "unknown",
        "reason_codes": route_document["reason_codes"],
        "considered": len(route_document["considered"]),
    }
