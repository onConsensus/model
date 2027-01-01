"""Synthetic rights and dispatch boundary checks."""

from copy import deepcopy
from typing import Any

from core import bundles as core
from oc.core.canonical import digest_bytes, pretty
from oc.core.contracts import SourceRef, Task
from oc.core.errors import Reason
from oc.core.interfaces import Action
from oc.retrieval.gate import Gate
from oc.retrieval.store import Store
from oc.review.ledger import ReviewLedger
from oc.rights.assessment import evaluate_derived, invalidation_plan
from oc.rights.policy import RightsPolicy, grant_subject
from oc.rights.reasons import RightsReason as R
from oc.router.registry import Registry
from oc.router.routing import route
from oc.sandbox.authority import TaskAuthority
from oc.sandbox.jobs import Job
from oc.sandbox.reasons import SandboxReason
from oc.sandbox.workers import Limits
from oc_testing import run_cli
from review.ledgers import Ledger
from rights.test_rights import ALLOW, DENY, ESSAY, EVIDENCE, POST, RESULT, UNKNOWN, Policy, lines
from rights.website import AS_OF, ISSUED, REPOSITORY, REVISION, confirmations, query, source
from router import bundles as models


def fake_digest(name: str) -> str:
    return digest_bytes(name.encode())


def exclusion(**changes: Any) -> dict[str, Any]:
    return {
        "withdrawal_id": "synthetic-withdrawal",
        "repository": REPOSITORY,
        "paths": [],
        "digests": [],
        "grants": [],
        "reason_code": "HOLDER_REQUEST",
    } | changes


class ScopedExceptions(Policy):
    def test_exact_source_and_span_are_required(self) -> None:
        span = lines(3, 5)
        grant = self.grant(RESULT)
        grant["source_scope"]["span"] = span.to_dict()
        self.confirm("rights_grant", grant_subject(grant))
        self.assertRights(self.ask(RESULT, Action.TRAIN, span=span), ALLOW)
        for candidate in (None, lines(3, 4), lines(3, 5, fake_digest("changed lines"))):
            result = self.ask(RESULT, Action.TRAIN, span=candidate)
            self.assertRights(result, UNKNOWN, R.RIGHTS_GRANT_OUT_OF_SCOPE, R.RIGHTS_NOT_STATED)
        for other in ("methodology/experiment-mirror/result.json", f"{EVIDENCE}/inputs/{RESULT}"):
            result = self.ask(other, Action.TRAIN, span=span, digest=source(RESULT)["digest"])
            self.assertRights(result, UNKNOWN, R.RIGHTS_GRANT_OUT_OF_SCOPE, R.RIGHTS_NOT_STATED)
        revision = "git:" + "f" * 40
        self.scope["revisions"].append(revision)
        self.assertRights(
            self.ask(RESULT, Action.TRAIN, span=span, revision=revision),
            UNKNOWN,
            R.RIGHTS_GRANT_OUT_OF_SCOPE,
            R.RIGHTS_NOT_STATED,
        )

    def test_legacy_or_one_instrument_does_not_authorize_multiple_terms(self) -> None:
        legacy = self.grant(RESULT, grant_id="legacy")
        del legacy["source_scope"]
        del legacy["instrument_digest"]
        self.confirm("rights_grant", grant_subject(legacy))
        self.assertRights(
            self.ask(RESULT, Action.TRAIN),
            UNKNOWN,
            R.RIGHTS_NOT_STATED,
            R.RIGHTS_GRANT_OUT_OF_SCOPE,
        )
        self.confirm("rights_grant", grant_subject(self.grant(RESULT)))
        rule = next(row for row in self.scope["rules"] if row["rule_id"] == "generated-evidence")
        rule["instruments"].append("cc-by-sa-4.0")
        found = self.ask(RESULT, Action.TRAIN)
        self.assertRights(found, UNKNOWN, R.RIGHTS_NOT_STATED, R.RIGHTS_GRANT_OUT_OF_SCOPE)

    def test_unconfirmed_and_overlapping_restrictions_fail_closed(self) -> None:
        self.confirm("rights_grant", grant_subject(self.grant(RESULT)))
        restriction = self.grant(RESULT, grant_id="restriction", effect="DENY")
        restriction["source_scope"]["span"] = lines(3, 5).to_dict()
        result = self.ask(RESULT, Action.TRAIN)
        self.assertRights(
            result,
            UNKNOWN,
            R.RIGHTS_NOT_STATED,
            R.RIGHTS_GRANT_NOT_CONFIRMED,
            R.RIGHTS_GRANT_REFUSED,
        )
        self.confirm("rights_grant", grant_subject(restriction))
        for span in (None, lines(2, 4), lines(3, 5, fake_digest("changed overlapping bytes"))):
            self.assertRights(
                self.ask(RESULT, Action.TRAIN, span=span),
                DENY,
                R.RIGHTS_GRANT_CONFLICT,
                R.RIGHTS_NOT_STATED,
            )
        self.assertRights(self.ask(RESULT, Action.TRAIN, span=lines(6, 8)), ALLOW)
        self.document["grants"].reverse()
        self.assertRights(
            self.ask(RESULT, Action.TRAIN), DENY, R.RIGHTS_GRANT_CONFLICT, R.RIGHTS_NOT_STATED
        )

    def test_future_or_foreign_context_cannot_confirm(self) -> None:
        self.assertRights(
            self.ask(RESULT, as_of="2026-01-09T00:00:00Z"),
            UNKNOWN,
            R.RIGHTS_POLICY_NOT_YET_VALID,
        )
        foreign = Ledger()
        foreign.document["project"] = "onedge"
        self.assertReason(Reason.PROJECT_MISMATCH, ReviewLedger, foreign.document)
        self.assertReason(Reason.INVALID_TIMESTAMP, self.ask, RESULT, as_of="2026-1-15T12:00:00Z")


class DerivedRights(Policy):
    def graph(self, *paths: str) -> tuple[str, dict[str, Any]]:
        target = fake_digest("synthetic dossier")
        intermediate = fake_digest("synthetic summary")
        leaves = [{"source": source(path), "span": None} for path in paths]
        return target, {
            "schema_version": "1.0",
            "artifacts": [
                {"digest": target, "inputs": [intermediate]},
                {"digest": intermediate, "inputs": [entry["source"]["digest"] for entry in leaves]},
            ],
            "sources": leaves,
        }

    def inspect(self, target: str, lineage: dict[str, Any], action: Action) -> dict[str, Any]:
        policy = RightsPolicy(self.document, ReviewLedger(self.ledger.document))
        return evaluate_derived(
            policy,
            {
                "schema_version": "1.0",
                "policy_revision": policy.revision,
                "artifact_digest": target,
                "lineage": lineage,
                "action": action.value,
                "audience": "operator",
                "as_of": AS_OF,
            },
        )

    def test_derived_use_requires_every_leaf_and_is_order_independent(self) -> None:
        target, graph = self.graph(RESULT, ESSAY)
        permit = self.inspect(target, graph, Action.REDISTRIBUTE)
        self.assertEqual(permit["result"], ALLOW)
        self.assertIn("SHARE_ALIKE", permit["obligations"])
        self.assertEqual(permit["expires"], self.document["valid_until"])
        self.assertEqual(len(permit["components"]), 2)
        graph["sources"].reverse()
        graph["artifacts"].reverse()
        graph["artifacts"][0]["inputs"].reverse()
        self.assertEqual(permit, self.inspect(target, graph, Action.REDISTRIBUTE))
        self.assertEqual(self.inspect(target, graph, Action.TRAIN)["result"], UNKNOWN)
        unknown_target, unknown = self.graph(RESULT, "_third_party/synthetic-input.txt")
        for action in (Action.TRAIN, Action.REDISTRIBUTE):
            decision = self.inspect(unknown_target, unknown, action)
            self.assertEqual(decision["result"], UNKNOWN)
            self.assertIn(R.RIGHTS_HOLDER_UNKNOWN, decision["reason_codes"])
        graph["sources"].pop()
        incomplete = self.inspect(target, graph, Action.REDISTRIBUTE)
        self.assertEqual(incomplete["result"], UNKNOWN)
        self.assertEqual(incomplete["missing"], [source(RESULT)["digest"]])
        self.assertIn(R.RIGHTS_LINEAGE_MISSING, incomplete["reason_codes"])

    def test_cycles_and_forbidden_backing_artifacts(self) -> None:
        target, graph = self.graph(RESULT, POST)
        graph["artifacts"][1]["inputs"].append(target)
        decision = self.inspect(target, graph, Action.RETRIEVE_LOCAL)
        self.assertEqual(decision["result"], DENY)
        self.assertIn(R.RIGHTS_EMBARGOED, decision["reason_codes"])
        self.assertIn(R.RIGHTS_LINEAGE_CYCLE, decision["reason_codes"])
        self.assertEqual(decision["obligations"], [])
        target, graph = self.graph(RESULT)
        graph["artifacts"][1]["inputs"].append(target)
        self.assertEqual(self.inspect(target, graph, Action.RETRIEVE_LOCAL)["result"], UNKNOWN)

    def test_revocation_plan_propagates_withdrawals_and_grant_rechecks(self) -> None:
        target, graph = self.graph(RESULT, ESSAY)
        self.grant(RESULT)
        self.document["withdrawals"].append(exclusion(paths=[ESSAY], grants=["synthetic-grant"]))
        policy = RightsPolicy(self.document)
        report = invalidation_plan(policy, graph)
        self.assertEqual(report["withdrawn_roots"], [source(ESSAY)["digest"]])
        self.assertIn(target, report["purge"])
        self.assertEqual(report["recheck"], [source(RESULT)["digest"]])
        graph["sources"].reverse()
        self.assertEqual(report, invalidation_plan(policy, graph))

    def test_cli_timeline_and_derived_query(self) -> None:
        directory = self.tempdir()
        policy, reviews, request = (
            directory / f"{name}.json" for name in ("policy", "log", "query")
        )
        policy.write_text(pretty(self.document))
        reviews.write_text(pretty(self.ledger.document))
        request.write_text(pretty(query(RESULT, Action.RETRIEVE_LOCAL)))
        args = ("rights", str(policy), str(request), "--reviews", str(reviews))
        code, history = run_cli(*args, "--at", "2026-01-09T00:00:00Z", "--at", ISSUED)
        self.assertEqual(code, 4)
        self.assertFalse(history["authorizes_live_use"])
        self.assertEqual([row["result"] for row in history["checks"]], [UNKNOWN, ALLOW, ALLOW])
        target, graph = self.graph(RESULT, ESSAY)
        active = RightsPolicy(self.document)
        request.write_text(
            pretty(
                {
                    "schema_version": "1.0",
                    "policy_revision": active.revision,
                    "artifact_digest": target,
                    "lineage": graph,
                    "action": Action.REDISTRIBUTE.value,
                    "audience": "operator",
                    "as_of": AS_OF,
                }
            )
        )
        code, report = run_cli(*args, "--derived")
        self.assertEqual((code, report["result"]), (0, ALLOW))
        request.write_text(pretty(graph))
        code, report = run_cli(*args, "--revocations")
        self.assertEqual((code, report["purge"]), (0, []))


class DispatchAgreement(Policy):
    def test_receipt_withdrawal_invalidates_same_revision_cached_artifacts(self) -> None:
        instrument = next(
            item for item in self.document["instruments"] if item["instrument_id"] == "cc0-1.0"
        )
        del instrument["permits"]["retrieve_local"]
        self.ledger = confirmations(self.document)
        body = b"synthetic authorized abstract\n"
        ref = SourceRef.from_dict(source(RESULT, digest=digest_bytes(body)))
        grant = self.grant(RESULT, actions=["retrieve_local"], digests=[ref.digest])
        subject = grant_subject(grant)
        self.confirm("rights_grant", subject)
        first = RightsPolicy(self.document, ReviewLedger(self.ledger.document))
        gate = Gate(first, first.revision, "operator", AS_OF)
        store = Store()
        self.addCleanup(store.close)
        self.assertEqual(store.admit(ref, lambda: body, gate, recorded_at=ISSUED, purposes=[]), ())
        doc = store.document(ref)
        assert doc is not None
        (chunk,) = store.chunks(doc)
        embedding = gate.check(ref, chunk.locator, Action.EMBED)
        self.assertIsNone(embedding.refusal)
        store.put_vector(chunk, "synthetic-embed", [0.2], first.revision, embedding.decision_digest)
        snippet, answer = fake_digest("cached snippet"), fake_digest("cached synthetic answer")
        store.put_derived(snippet, "snippet", "synthetic snippet", [ref.digest], first.revision)
        store.put_derived(answer, "answer", "synthetic answer", [snippet], first.revision)
        self.assertEqual(store.get_derived(answer, gate), "synthetic answer")

        self.ledger.decide(
            "fixture-owner",
            "rights_grant",
            "2026-01-11T00:00:00Z",
            outcome="WITHDRAW",
            subject_digest=subject,
        )
        fresh = RightsPolicy(self.document, ReviewLedger(self.ledger.document))
        self.assertEqual(fresh.revision, first.revision)
        new_gate = Gate(fresh, fresh.revision, "operator", AS_OF)
        self.assertIsNone(store.get_derived(answer, new_gate))
        store.reconcile(new_gate)
        self.assertIsNone(store.vector(chunk, "synthetic-embed"))
        self.assertIsNone(store.get_derived(answer, gate))
        self.assertIsNotNone(store.document(ref))  # Storage has its own confirmed permission.

    def test_current_stale_and_withdrawn_rights_in_three_consumers(self) -> None:
        source_row = source(RESULT)
        source_ref = SourceRef.from_dict(source_row)
        reviewer = ReviewLedger(self.ledger.document)
        first = RightsPolicy(self.document, reviewer)
        changed = deepcopy(self.document)
        changed["withdrawals"].append(
            exclusion(digests=[source_ref.digest], digest_scope="whole_source")
        )
        withdrawal = RightsPolicy(changed, reviewer)
        tools = ("retrieve", "sandbox.test")
        card = models.card()
        quals = models.Reviews().qualify(card)
        for policy, revision, at, permitted in (
            (first, first.revision, AS_OF, True),
            (first, first.revision, "2026-01-09T00:00:00Z", False),
            (first, first.revision, self.document["valid_until"], False),
            (withdrawal, first.revision, AS_OF, False),
            (withdrawal, withdrawal.revision, AS_OF, False),
        ):
            with self.subTest(policy=policy.revision, revision=revision, time=at):
                data = core.documents()["task"]
                data.update(
                    as_of=at,
                    policy_revision=revision,
                    source_refs=[source_row],
                    requested_tools=list(tools),
                )
                data["budget"]["max_tokens"] = 10_000
                task = Task.from_dict(data, known_tools=tools)
                self.assertEqual(
                    Gate(policy, revision, "operator", at)
                    .check(source_ref, None, Action.RETRIEVE_LOCAL)
                    .refusal
                    is None,
                    permitted,
                )
                choice = route(
                    task,
                    models.request(),
                    models.environment(),
                    Registry(models.registry(card)),
                    rights=policy,
                    reviews=quals,
                    tools=tools,
                )
                self.assertEqual(choice["card_id"] == "fake-local", permitted, choice)
                job = Job(
                    "synthetic-audit",
                    task.digest,
                    at,
                    "operator",
                    REPOSITORY,
                    REVISION,
                    fake_digest("synthetic source tree"),
                    "test",
                    {},
                    (),
                    (),
                    None,
                    None,
                    Limits(wall_ms=1000),
                    fake_digest("synthetic job"),
                )
                authority = TaskAuthority(task, policy, "operator")
                if permitted:
                    self.assertEqual(
                        authority.sources(job, proposes=False, at=at), {RESULT: source_ref.digest}
                    )
                else:
                    self.assertReason(
                        SandboxReason.SANDBOX_SOURCE_NOT_AUTHORIZED,
                        authority.sources,
                        job,
                        proposes=False,
                        at=at,
                    )
