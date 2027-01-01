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
from oc.core.errors import OcError
from oc.core.interfaces import Action, ReviewRegistry, RightsEvaluator, RightsResult
from oc.core.schema import validate
from oc.router.reasons import RouterReason as R
from oc.router.registry import ModelCard, Registry, correlation_groups, is_qualified
from oc.router.roles import CAPABILITIES, OPERATIONS, ROLES, Mode, Operation
from oc.runtime.hardware import BACKENDS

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
    excluded_cards: frozenset[str]


def _rights_allow(context: Context, action: Action) -> bool:
    task = context.task
    now = parse_time(task.as_of)
    for source in task.source_refs:
        decision = context.rights.evaluate(
            source, None, action, AUDIENCE, task.as_of, task.policy_revision
        )
        if decision.result is not RightsResult.ALLOW:
            return False
        if decision.policy_revision != task.policy_revision:
            return False
        if decision.expires is not None and parse_time(decision.expires) <= now:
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
        and decision.role == "release_owner"
        and parse_time(decision.decided_at) <= now
        and (decision.expires is None or parse_time(decision.expires) > now)
        for decision in context.reviews.decisions(subject, task.as_of)
    )


def hosted_permission_subject(task_digest: str, card: ModelCard) -> str:
    """The digest a human hosted-transfer decision has to name."""
    return digest_object("hosted_transfer", {"task": task_digest, "card": card.digest})


def _known_capacity(measurement: dict[str, Any]) -> int | None:
    value: int | None = measurement["value"] if measurement["basis"] != "UNKNOWN" else None
    return value


def workload_environment_digest(environment: dict[str, Any]) -> str:
    """Bind observations to the machine, backend builds and memory pools they describe."""
    snapshot = {name: value for name, value in environment.items() if name != "local_measurements"}
    return digest_object("route_workload_environment", snapshot)


def _measured(context: Context, card: ModelCard) -> tuple[int, int] | None:
    environment = context.environment
    if (
        card.hosted
        or not environment.get("machine_digest")
        or card.data["runtime"] not in environment.get("local_builds", {})
    ):
        return None
    request = digest_object("route_request", context.request)
    observed_on = workload_environment_digest(environment)
    now = parse_time(context.task.as_of)
    matched = [
        row
        for row in environment.get("local_measurements", ())
        if row["card_digest"] == card.digest
        and row["request_digest"] == request
        and row["environment_digest"] == observed_on
        and row["basis"] == "MEASURED"
        and row["samples"] >= 20
        and parse_time(row["recorded_at"]) <= now < parse_time(row["valid_until"])
        and row["peak_memory_bytes"] is not None
        and row["p95_latency_ms"] is not None
    ]
    if len(matched) != 1:
        return None
    memory: int = matched[0]["peak_memory_bytes"]
    latency: int = matched[0]["p95_latency_ms"]
    return memory, latency


def _capacity(context: Context, card: ModelCard) -> tuple[int | None, int | None]:
    memory = _known_capacity(card.data["memory_bytes"])
    latency = _known_capacity(card.data["p95_latency_ms"])
    if context.request.get("require_measured_workload"):
        observed = _measured(context, card)
        if observed is None:
            return None, None
        memory = max(memory or 0, observed[0])
        latency = max(latency or 0, observed[1])
    return memory, latency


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
    tools_match = "tool_use" not in needed or operation.tool in data.get("supported_tools", ())
    need(needed <= set(data["capabilities"]) and tools_match, R.ROUTER_CAPABILITY_MISSING)
    need(set(request["modalities"]) <= set(data["input_modalities"]), R.ROUTER_MODALITY_UNSUPPORTED)
    need(card.id not in context.excluded_cards, R.ROUTER_CORRELATED_REVIEWER)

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
    memory, latency = _capacity(context, card)
    if request.get("require_measured_workload"):
        need(memory is not None and latency is not None, R.ROUTER_WORKLOAD_UNMEASURED)
    if card.hosted:
        need(data["runtime"] == "hosted-api", R.ROUTER_RUNTIME_UNAVAILABLE)
        need(sensitivity == "public", R.ROUTER_SENSITIVITY_BLOCKED)
        need(not environment["offline"], R.ROUTER_OFFLINE)
        if request.get("local_only") or request.get("require_measured_workload"):
            need(False, R.ROUTER_LOCAL_REQUIRED)
        else:
            need(_rights_allow(context, Action.TRANSFER_HOSTED), R.ROUTER_RIGHTS_BLOCKED)
            need(_hosted_permitted(context, card), R.ROUTER_HOSTED_NOT_PERMITTED)
    else:
        accelerator = data.get("accelerator")
        backend = BACKENDS.get(data["runtime"], frozenset())
        need(bool(backend), R.ROUTER_RUNTIME_UNAVAILABLE)
        need(card.id in environment["installed_cards"], R.ROUTER_NOT_INSTALLED)
        available = environment["available_memory_bytes"]
        if accelerator is not None:
            devices = environment.get("devices", {})
            need(
                accelerator in backend and accelerator in devices, R.ROUTER_ACCELERATOR_UNAVAILABLE
            )
            available = devices.get(accelerator)
        need(
            memory is not None and available is not None and memory <= available,
            R.ROUTER_MEMORY_EXCEEDED,
        )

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
    memory, latency = _capacity(context, card)
    return (
        card.hosted,
        card.cost_microusd(request["input_tokens"], request["output_tokens"]),
        memory or 0,
        latency,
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
    excluded = set(request["exclude_families"])
    blocked = frozenset(
        card.id
        for group in correlation_groups(registry.cards)
        if excluded and any(member.family in excluded for member in group)
        for card in group
    )
    context = Context(task, request, environment, registry, rights, reviews, tools, blocked)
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
    """A compact route summary. Use operations.event_for for an EventSink event."""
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


@dataclass(frozen=True, slots=True)
class EnsembleOptions:
    route_digest: str
    correlation_groups: tuple[tuple[str, ...], ...]

    @property
    def independent_verification(self) -> bool:
        return False


def ensemble_options(route_document: dict[str, Any], registry: Registry) -> EnsembleOptions:
    """Group individually eligible local candidates without scheduling or authorizing calls."""
    validate(route_document, "v1/router/route.schema.json")
    body = {key: value for key, value in route_document.items() if key != "route_digest"}
    digest = digest_object("route", body)
    if (
        route_document["route_digest"] != digest
        or route_document["registry_digest"] != registry.digest
    ):
        raise OcError(R.ROUTER_ROUTE_MISMATCH, "the route or its registry changed")
    if route_document["kind"] != "MODEL":
        return EnsembleOptions(digest, ())
    eligible = {entry["card_id"] for entry in route_document["considered"] if entry["eligible"]}
    groups = tuple(
        local
        for group in correlation_groups(registry.cards)
        if (local := tuple(card.id for card in group if card.id in eligible and not card.hosted))
    )
    return EnsembleOptions(digest, groups)
