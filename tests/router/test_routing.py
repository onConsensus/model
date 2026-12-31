import copy
import json
import subprocess
import sys
import unittest
from dataclasses import replace
from typing import Any

from core.test_schema import valid_task
from oc.core.canonical import digest_bytes, digest_object, pretty
from oc.core.contracts import Task
from oc.core.errors import Reason
from oc.core.extensions import known_tools
from oc.core.interfaces import Action, RightsDecision, RightsResult
from oc.router.reasons import RouterReason
from oc.router.registry import DECISION_TYPE, Registry, independent_families, qualification_subject
from oc.router.roles import CAPABILITIES, OPERATIONS, ROLES, Mode
from oc.router.routing import (
    HOSTED_DECISION,
    ensemble_options,
    hosted_permission_subject,
    route,
    route_event,
    workload_environment_digest,
)
from oc_testing import FIXTURES, ROOT, Case, run_cli, write_tree
from review.ledgers import Ledger, receipt
from router import bundles
from router.bundles import (
    Reviews,
    card,
    environment,
    hosted_card,
    human_decision,
    qualification,
    registry,
    request,
)

TOOLS = known_tools()


class Rights:
    """Allows the listed actions on every source."""

    def __init__(self, *actions: Action, revision: str | None = None) -> None:
        self.actions = actions
        self.revision = revision

    def evaluate(
        self, subject: Any, span: Any, action: Action, audience: str, as_of: str, policy: str
    ) -> RightsDecision:
        result = RightsResult.ALLOW if action in self.actions else RightsResult.UNKNOWN
        return RightsDecision(result, self.revision or policy, "sha256:" + "0" * 64)


def make_task(
    sensitivity: str = "public",
    requested: tuple[str, ...] = ("claim.explain", "retrieve"),
    **budget: int,
) -> Task:
    data = valid_task()
    data["requested_tools"] = list(requested)
    data["budget"] = {
        "max_wall_ms": 1000, "max_tokens": 10_000, "max_cost_microusd": 10_000, "max_tool_calls": 1,
    } | budget  # fmt: skip
    data["source_refs"][0]["sensitivity"] = sensitivity
    return Task.from_dict(data, known_tools=TOOLS)


class RouteCase(Case):
    def route(self, *cards: dict[str, Any], **options: Any) -> dict[str, Any]:
        """Route with everything permitted, apart from what `options` changes."""
        cards = cards or (card(),)
        return route(
            options.get("task") or make_task(),
            options.get("request") or request(),
            options.get("environment") or environment(),
            Registry(registry(*cards)),
            rights=options.get("rights") or Rights(Action.RETRIEVE_LOCAL),
            reviews=options.get("reviews") or Reviews().qualify(*cards),
            tools=options.get("tools", TOOLS),
        )

    def assertRefused(self, code: str, *cards: dict[str, Any], **options: Any) -> None:
        """The only candidate is refused for exactly this reason."""
        document = self.route(*cards, **options)
        self.assertEqual(document["kind"], "ABSTAIN")
        self.assertEqual(document["reason_codes"], ["ROUTER_NO_ELIGIBLE_ROUTE"])
        self.assertEqual([item["reason_codes"] for item in document["considered"]], [[code]])
        self.assertIsNone(document["card_id"])

    def assertAbstains(self, code: str, **options: Any) -> None:
        document = self.route(**options)
        self.assertEqual((document["kind"], document["reason_codes"]), ("ABSTAIN", [code]))
        self.assertEqual(document["considered"], [])


class Routes(RouteCase):
    def test_exact_tool_needs_no_model(self) -> None:
        document = self.route(request=request(operation="claim.explain"))
        self.assertEqual((document["kind"], document["tool"]), ("DETERMINISTIC", "claim.explain"))
        self.assertIsNone(document["card_id"])

    def test_exact_operation_never_falls_back_to_a_model(self) -> None:
        ask = request(operation="claim.explain")
        self.assertAbstains("ROUTER_TOOL_UNAVAILABLE", request=ask, tools={"retrieve"})

    def test_qualified_local_model(self) -> None:
        document = self.route()
        self.assertEqual((document["kind"], document["card_id"]), ("MODEL", "fake-local"))
        self.assertEqual(document["role"], "literature")

    def test_refused_requests(self) -> None:
        self.assertAbstains("ROUTER_UNKNOWN_OPERATION", request=request(operation="do.anything"))
        self.assertAbstains("ROUTER_HUMAN_DECISION", request=request(operation="claim.approve"))
        self.assertAbstains(
            "ROUTER_UNKNOWN_CAPABILITY", request=request(required_capabilities=["telepathy"])
        )
        self.assertAbstains("ROUTER_TOOL_BLOCKED", request=request(operation="ci.diagnose"))

    def test_private_context(self) -> None:
        self.assertRefused("ROUTER_SENSITIVITY_BLOCKED", task=make_task("restricted"))
        self.assertEqual(self.route(task=make_task("internal"))["kind"], "MODEL")

    def test_rights(self) -> None:
        self.assertRefused("ROUTER_RIGHTS_BLOCKED", rights=Rights())
        self.assertRefused("ROUTER_RIGHTS_BLOCKED", rights=Rights(Action.INDEX))
        other = Rights(Action.RETRIEVE_LOCAL, revision="sha256:" + "1" * 64)
        self.assertRefused("ROUTER_RIGHTS_BLOCKED", rights=other)

    def test_budget(self) -> None:
        self.assertRefused("ROUTER_BUDGET_EXCEEDED", task=make_task(max_tokens=1199))
        self.assertEqual(self.route(task=make_task(max_tokens=1200))["kind"], "MODEL")
        self.assertRefused("ROUTER_BUDGET_EXCEEDED", task=make_task(max_tool_calls=0))
        self.assertRefused("ROUTER_LATENCY_EXCEEDED", task=make_task(max_wall_ms=499))
        unpriced = card(
            cost={
                "input_microusd_per_million_tokens": None,
                "output_microusd_per_million_tokens": 0,
            }
        )
        self.assertRefused("ROUTER_BUDGET_EXCEEDED", unpriced)

    def test_qualification_needs_a_recorded_human_decision(self) -> None:
        self.assertRefused("ROUTER_UNQUALIFIED", reviews=Reviews())
        original = card()
        reviews = Reviews().qualify(original)
        # The same decision does not carry over to another artifact or runtime.
        for change in (
            {"artifact": original["artifact"] | {"revision": "1" * 40}},
            {"quantization": {"method": "none", "bits": 4}},
            {"context_tokens": 16384},
            {"allowed_sensitivity": ["public", "internal", "restricted"]},
            {"family": "synthetic-different"},
            {"input_modalities": ["text", "image"]},
            {"capabilities": ["citations", "code", "tool_use"]},
            {"max_output_tokens": 1025},
            {"license": original["license"] | {"id": "another-license"}},
            {"p95_latency_ms": {"value": 10, "basis": "ESTIMATED"}},
        ):
            with self.subTest(change=change):
                self.assertRefused("ROUTER_UNQUALIFIED", card(**change), reviews=reviews)
        for change in (
            {"expires": bundles.AS_OF},
            {"decision_type": "editorial"},
            {"role": "release_owner"},
            {"receipt_digest": "sha256:" + "2" * 64},
            {"decided_at": "2026-02-01T00:00:00Z"},
        ):
            with self.subTest(change=change):
                held = reviews.held[0]
                changed = {name: getattr(held, name) for name in held.__slots__} | change
                changed_reviews = Reviews([type(held)(**changed)])
                self.assertRefused("ROUTER_UNQUALIFIED", original, reviews=changed_reviews)

    def test_qualification_scope(self) -> None:
        self.assertRefused("ROUTER_UNQUALIFIED", request=request(complexity="high"))
        self.assertRefused(
            "ROUTER_UNQUALIFIED", card(qualifications=[qualification(role="software")])
        )
        expired = card(qualifications=[qualification(expires=bundles.AS_OF)])
        self.assertRefused("ROUTER_UNQUALIFIED", expired)
        self.assertRefused("ROUTER_UNQUALIFIED", request=request(operation="edit.suggest"))

    def test_card_state(self) -> None:
        self.assertRefused("ROUTER_CARD_STALE", card(valid_until=bundles.AS_OF))
        self.assertRefused("ROUTER_CARD_INACTIVE", card(state="withdrawn"))
        self.assertRefused("ROUTER_CARD_INACTIVE", card(state="candidate"))
        self.assertRefused(
            "ROUTER_CARD_INCOMPLETE", card(license={"id": None, "text_digest": None})
        )
        self.assertRefused("ROUTER_CARD_INCOMPLETE", card(kind="embed"))

    def test_capacity(self) -> None:
        self.assertRefused("ROUTER_CONTEXT_EXCEEDED", card(context_tokens=1199))
        self.assertRefused("ROUTER_CONTEXT_EXCEEDED", card(max_output_tokens=199))
        self.assertRefused(
            "ROUTER_MEMORY_EXCEEDED", environment=environment(available_memory_bytes=1)
        )
        self.assertRefused(
            "ROUTER_MEMORY_EXCEEDED", environment=environment(available_memory_bytes=None)
        )
        unknown = {"value": None, "basis": "UNKNOWN"}
        self.assertRefused("ROUTER_MEMORY_EXCEEDED", card(memory_bytes=unknown))
        self.assertRefused("ROUTER_LATENCY_EXCEEDED", card(p95_latency_ms=unknown))
        self.assertRefused("ROUTER_LATENCY_EXCEEDED", card(p95_latency_ms=unknown | {"value": 1}))
        self.assertRefused("ROUTER_MEMORY_EXCEEDED", card(memory_bytes=unknown | {"value": 1}))
        self.assertRefused("ROUTER_MODALITY_UNSUPPORTED", request=request(modalities=["image"]))
        self.assertRefused("ROUTER_CAPABILITY_MISSING", card(capabilities=["code"]))
        self.assertRefused("ROUTER_RUNTIME_UNAVAILABLE", environment=environment(runtimes=[]))
        self.assertRefused("ROUTER_NOT_INSTALLED", environment=environment(installed_cards=[]))

    def test_reviewer_from_the_same_family(self) -> None:
        ask = request(exclude_families=["synthetic-a"])
        self.assertRefused("ROUTER_CORRELATED_REVIEWER", request=ask)
        same = Registry(registry(card(), card("fake-small"))).cards
        self.assertEqual(independent_families(same), 1)

    def test_explicit_accelerator_uses_its_own_memory_pool(self) -> None:
        model = card(accelerator="cuda")
        exact = environment(devices={"cuda": 4 * bundles.GIB})
        self.assertEqual(self.route(model, environment=exact)["kind"], "MODEL")
        self.assertRefused(
            "ROUTER_MEMORY_EXCEEDED", model, environment=environment(devices={"cuda": None})
        )
        refused = self.route(model, environment=environment(devices={"cpu": 64 * bundles.GIB}))
        self.assertEqual(refused["kind"], "ABSTAIN")
        self.assertIn("ROUTER_ACCELERATOR_UNAVAILABLE", refused["considered"][0]["reason_codes"])

    def test_correlated_artifact_aliases_stay_in_one_group(self) -> None:
        first = card()
        alias = card("fake-small", family="synthetic-other", artifact=first["artifact"])
        third = card("fake-third", family="synthetic-third")
        models = Registry(registry(first, alias, third))
        env = environment(installed_cards=["fake-local", "fake-small", "fake-third"])
        report = self.route(first, alias, third, environment=env)
        plan = ensemble_options(report, models)
        self.assertEqual(plan.correlation_groups, (("fake-local", "fake-small"), ("fake-third",)))
        self.assertFalse(plan.independent_verification)
        filtered = self.route(
            first, alias, third, environment=env, request=request(exclude_families=["synthetic-a"])
        )
        self.assertEqual(filtered["card_id"], "fake-third")
        self.assertEqual(ensemble_options(filtered, models).correlation_groups, (("fake-third",),))
        self.assertReason(
            "ROUTER_ROUTE_MISMATCH", ensemble_options, report | {"card_id": "fake-third"}, models
        )

    def test_a_tool_using_model_needs_registered_tool_support(self) -> None:
        model = card(capabilities=["citations", "tool_use"])
        asked = request(required_capabilities=["tool_use"])
        self.assertRefused("ROUTER_CAPABILITY_MISSING", model, request=asked)
        self.assertEqual(
            self.route(model | {"supported_tools": ["retrieve"]}, request=asked)["kind"], "MODEL"
        )

    def test_cheapest_adequate_local_model_wins(self) -> None:
        small = card("fake-small", memory_bytes={"value": bundles.GIB, "basis": "ESTIMATED"})
        for cards in ((card(), small), (small, card())):
            self.assertEqual(self.route(*cards)["card_id"], "fake-small")

    def test_no_card_at_all(self) -> None:
        document = route(
            make_task(), request(), environment(), Registry(registry()),
            rights=Rights(Action.RETRIEVE_LOCAL), reviews=Reviews(), tools=TOOLS,
        )  # fmt: skip
        self.assertEqual(document["reason_codes"], ["ROUTER_NO_ELIGIBLE_ROUTE"])


class Hosted(RouteCase):
    """A hosted model needs a network, transfer rights and a decision for this task."""

    def hosted(self, **options: Any) -> dict[str, Any]:
        model = options.pop("card", None) or hosted_card()
        task = options.pop("task", None) or make_task()
        subject = hosted_permission_subject(task.digest, Registry(registry(model)).cards[0])
        receipt = "sha256:" + "3" * 64
        reviews = Reviews([human_decision(subject, HOSTED_DECISION, receipt)]).qualify(model)
        permission = {
            "task_digest": task.digest,
            "card_id": "fake-hosted",
            "decision_digest": receipt,
        }
        defaults: dict[str, Any] = {
            "task": task,
            "request": request(hosted_permission=permission),
            "environment": environment(offline=False, runtimes=["fake", "hosted-api"]),
            "rights": Rights(Action.RETRIEVE_LOCAL, Action.TRANSFER_HOSTED),
            "reviews": reviews,
        }
        return self.route(model, *options.pop("others", ()), **(defaults | options))

    def refusal(self, **options: Any) -> list[str]:
        document = self.hosted(**options)
        self.assertEqual(document["kind"], "ABSTAIN")
        codes: list[str] = document["considered"][0]["reason_codes"]
        return codes

    def test_permitted(self) -> None:
        document = self.hosted()
        self.assertEqual(document["card_id"], "fake-hosted")
        self.assertEqual(document["reason_codes"], ["ROUTER_HOSTED_PERMITTED"])
        self.assertEqual(self.refusal(task=make_task("internal")), ["ROUTER_SENSITIVITY_BLOCKED"])

    def test_refused(self) -> None:
        offline = environment(offline=True, runtimes=["hosted-api"])
        self.assertEqual(self.refusal(environment=offline), ["ROUTER_OFFLINE"])
        local_only = Rights(Action.RETRIEVE_LOCAL)
        self.assertEqual(self.refusal(rights=local_only), ["ROUTER_RIGHTS_BLOCKED"])
        self.assertEqual(self.refusal(request=request()), ["ROUTER_HOSTED_NOT_PERMITTED"])
        self.assertEqual(
            self.refusal(reviews=Reviews().qualify(hosted_card())), ["ROUTER_HOSTED_NOT_PERMITTED"]
        )
        # 1000 tokens in and 200 out cost 2000 micro-dollars.
        poor = make_task(max_cost_microusd=1999)
        self.assertEqual(self.refusal(task=poor), ["ROUTER_BUDGET_EXCEEDED"])
        self.assertEqual(self.hosted(task=make_task(max_cost_microusd=2000))["kind"], "MODEL")

    def test_permission_for_another_task(self) -> None:
        other = make_task(max_tokens=9_999)
        permission = {
            "task_digest": other.digest,
            "card_id": "fake-hosted",
            "decision_digest": "sha256:" + "3" * 64,
        }
        ask = request(hosted_permission=permission)
        self.assertEqual(self.refusal(request=ask), ["ROUTER_HOSTED_NOT_PERMITTED"])

    def test_local_is_preferred_and_never_escalates_silently(self) -> None:
        local = card()
        both = environment(offline=False, runtimes=["fake", "hosted-api"])
        document = self.route(local, hosted_card(), environment=both)
        self.assertEqual(document["card_id"], "fake-local")
        document = self.route(
            local, hosted_card(), environment=environment(offline=False, runtimes=["hosted-api"])
        )
        self.assertEqual(document["kind"], "ABSTAIN")

    def test_explicit_local_scope_refuses_even_an_approved_hosted_card(self) -> None:
        task = make_task()
        ask = request(
            local_only=True,
            hosted_permission={
                "task_digest": task.digest,
                "card_id": "fake-hosted",
                "decision_digest": "sha256:" + "3" * 64,
            },
        )
        self.assertEqual(self.refusal(task=task, request=ask), ["ROUTER_LOCAL_REQUIRED"])


class ScopedMeasurements(RouteCase):
    def inputs(self, model: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        ask = request(require_measured_workload=True)
        host = environment(
            machine_digest=digest_bytes(b"synthetic machine"),
            local_builds={"fake": digest_bytes(b"synthetic build")},
        )
        observed = {
            "card_digest": Registry(registry(model)).cards[0].digest,
            "environment_digest": workload_environment_digest(host),
            "request_digest": digest_object("route_request", ask),
            "evidence_digest": digest_bytes(b"synthetic sample receipt"),
            "basis": "MEASURED",
            "samples": 20,
            "recorded_at": "2026-01-01T00:00:00Z",
            "valid_until": "2099-01-01T00:00:00Z",
            "peak_memory_bytes": 4 * 1024**3,
            "p95_latency_ms": 600,
        }
        return ask, host | {"local_measurements": [observed]}

    def test_exact_workload_match_and_budget_checks(self) -> None:
        model = card()
        ask, host = self.inputs(model)
        self.assertEqual(self.route(model, request=ask, environment=host)["kind"], "MODEL")
        for field, value, reason in (
            ("p95_latency_ms", 1001, "ROUTER_LATENCY_EXCEEDED"),
            ("peak_memory_bytes", 9 * 1024**3, "ROUTER_MEMORY_EXCEEDED"),
        ):
            changed = copy.deepcopy(host)
            changed["local_measurements"][0][field] = value
            self.assertRefused(reason, model, request=ask, environment=changed)
        for changed in (
            ask | {"input_tokens": ask["input_tokens"] + 1},
            ask | {"required_capabilities": ["code"]},
        ):
            routed = self.route(model, request=changed, environment=host)
            self.assertIn("ROUTER_WORKLOAD_UNMEASURED", routed["considered"][0]["reason_codes"])

    def test_unknown_stale_mixed_or_moved_samples_cannot_support_a_route(self) -> None:
        model = card()
        ask, host = self.inputs(model)
        for field, value in (
            ("basis", "UNKNOWN"),
            ("samples", 19),
            ("valid_until", "2026-01-02T00:00:00Z"),
            ("card_digest", digest_bytes(b"some other card")),
        ):
            with self.subTest(field=field):
                changed = copy.deepcopy(host)
                changed["local_measurements"][0][field] = value
                result = self.route(model, request=ask, environment=changed)
                self.assertEqual(result["kind"], "ABSTAIN")
                self.assertIn("ROUTER_WORKLOAD_UNMEASURED", result["considered"][0]["reason_codes"])
        profile = host["local_measurements"][0]
        duplicated = [profile, profile | {"evidence_digest": digest_bytes(b"other sample receipt")}]
        for changed in (
            host | {"local_measurements": duplicated},
            host | {"local_builds": {"fake": digest_bytes(b"mutated backend")}},
            host | {"machine_digest": digest_bytes(b"other machine")},
        ):
            result = self.route(model, request=ask, environment=changed)
            self.assertEqual(result["kind"], "ABSTAIN")
            self.assertIn("ROUTER_WORKLOAD_UNMEASURED", result["considered"][0]["reason_codes"])

    def test_expired_rights_do_not_reach_model_ranking(self) -> None:
        class OldRights(Rights):
            def evaluate(self, *args: Any, **kwargs: Any) -> RightsDecision:
                decision = super().evaluate(*args, **kwargs)
                return replace(decision, expires="2026-01-02T00:00:00Z")

        self.assertRefused("ROUTER_RIGHTS_BLOCKED", rights=OldRights(Action.RETRIEVE_LOCAL))


class Properties(RouteCase):
    def test_roles_and_operations_are_consistent(self) -> None:
        self.assertEqual(len(ROLES), 11)
        words = ("approve", "merge", "publish", "release", "sign", "deploy", "train")
        for role in ROLES.values():
            for tool in role.tools:
                self.assertFalse(any(word in tool for word in words), tool)
        for operation in OPERATIONS.values():
            self.assertIn(operation.role, ROLES)
            self.assertLessEqual(operation.capabilities, CAPABILITIES)
            self.assertEqual(operation.tool is None, operation.mode is Mode.HUMAN)
            if operation.tool:
                self.assertIn(operation.tool, ROLES[operation.role].tools)

    def test_every_tool_is_registered_by_its_area(self) -> None:
        for role in ROLES.values():
            with self.subTest(role.id):
                self.assertEqual(role.tools - set(known_tools()), set())

    def test_every_exact_operation_reaches_its_tool(self) -> None:
        exact = [item for item in OPERATIONS.values() if item.mode is Mode.EXACT]
        self.assertEqual(len(exact), 9)
        for operation in exact:
            with self.subTest(operation.id):
                assert operation.tool is not None
                task = make_task(requested=(operation.tool,))
                document = self.route(task=task, request=request(operation=operation.id))
                self.assertEqual(
                    (document["kind"], document["tool"]), ("DETERMINISTIC", operation.tool)
                )
                self.assertEqual(known_tools()[operation.tool].effect, "read")

    def test_no_route_grants_approval(self) -> None:
        for name in (*OPERATIONS, "unknown"):
            document = self.route(request=request(operation=name))
            self.assertIs(document["grants_approval"], False)
            if name in OPERATIONS and OPERATIONS[name].mode is Mode.HUMAN:
                self.assertEqual(document["kind"], "ABSTAIN")

    def test_deterministic_and_order_independent(self) -> None:
        cards = [card(), card("fake-small"), hosted_card()]
        first, second = self.route(*cards), self.route(*copy.deepcopy(cards))
        self.assertEqual(first, second)
        turned = self.route(*reversed(cards))
        self.assertEqual(first["considered"], turned["considered"])
        self.assertEqual(first["card_id"], turned["card_id"])

    def test_requests_cannot_carry_text(self) -> None:
        for extra in ("prompt", "notes", "messages"):
            self.assertReason(
                Reason.SCHEMA_INVALID, self.route, request=request() | {extra: "canary"}
            )

    def test_event_has_no_content(self) -> None:
        document = self.route(request=request(operation="canary-operation"))
        self.assertNotIn("canary", json.dumps(route_event(document)))
        self.assertEqual(route_event(self.route())["kind"], "MODEL")

    def test_registry(self) -> None:
        self.assertReason(RouterReason.ROUTER_REGISTRY_INVALID, Registry, registry(card(), card()))
        self.assertReason(Reason.SCHEMA_INVALID, Registry, registry(card(owner="x")))
        self.assertReason(Reason.UNSUPPORTED_VERSION, Registry, {"schema_version": "2.0"})
        original = card()
        loaded = Registry(registry(original)).cards[0]
        original["artifact"]["revision"] = "1" * 40
        loaded.data["artifact"]["revision"] = "2" * 40
        self.assertEqual(loaded.data["artifact"]["revision"], "0" * 40)


class CommandLine(Case):
    def test_local_review_ledger_can_qualify_the_fake_card(self) -> None:
        folder = self.tempdir()
        model = card()
        data = make_task().to_dict()
        reference = FIXTURES / "router" / "exact" / "policy.json"
        policy = json.loads(reference.read_text())
        policy["rules"] = [
            policy["rules"][0] | {"source_id": item["source_id"]} for item in data["source_refs"]
        ]
        data["policy_revision"] = digest_object("policy_snapshot", policy)
        write_tree(
            folder,
            {
                "task.json": pretty(data).encode(),
                "request.json": pretty(request()).encode(),
                "environment.json": pretty(environment()).encode(),
                "registry.json": pretty(registry(model)).encode(),
                "policy.json": pretty(policy).encode(),
            },
        )
        subject = qualification_subject(model, model["qualifications"][0])
        verifier = "synthetic-reviewer"
        ledger = Ledger().person(verifier, "verifier").person("synthetic-author", "author")
        ledger.subject(subject).contribution("synthetic-author", "author", digest=subject)
        ledger.add(
            "assignment",
            assignment_id="synthetic-model-review",
            identity_ref=verifier,
            subject_digest=subject,
            decision_type=DECISION_TYPE,
        )
        ledger.add(
            "receipt",
            "2026-01-02T00:00:00Z",
            **receipt(verifier, DECISION_TYPE, subject_digest=subject, role="verifier"),
        )
        decision = ledger.document["entries"][-1]["body"]
        model["qualifications"][0]["decision_digest"] = digest_object("review.receipt", decision)
        (folder / "registry.json").write_text(pretty(registry(model)), encoding="utf-8")
        reviews = folder / "local-reviews.json"
        reviews.write_text(pretty(ledger.document), encoding="utf-8")
        self.assertEqual(run_cli("route", str(folder))[0], 4)
        status, chosen = run_cli("route", str(folder), "--review-ledger", str(reviews))
        self.assertEqual((status, chosen.get("card_id")), (0, "fake-local"), chosen)

    def test_committed_fixtures(self) -> None:
        for name, files in bundles.committed().items():
            for path, data in files.items():
                self.assertEqual((FIXTURES / "router" / name / path).read_bytes(), data)

    def test_replay(self) -> None:
        for name, code, reason in (
            ("exact", 0, "ROUTER_EXACT_TOOL"),
            ("human-only", 4, "ROUTER_HUMAN_DECISION"),
        ):
            command = [sys.executable, "-m", "oc", "route", str(FIXTURES / "router" / name)]
            runs = [
                subprocess.run(command, env={"PYTHONPATH": str(ROOT / "src")}, capture_output=True)
                for _ in range(2)
            ]
            self.assertEqual([run.returncode for run in runs], [code] * 2, runs[0].stderr)
            self.assertEqual(runs[0].stdout, runs[1].stdout)
            self.assertEqual(json.loads(runs[0].stdout)["reason_codes"], [reason])


if __name__ == "__main__":
    unittest.main()
