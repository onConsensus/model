"""The model can propose a registered call. Verification reruns only admitted inputs."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from unittest.mock import patch

from oc.core.canonical import canonical_bytes, digest_bytes, digest_object, load_file
from oc.core.contracts import Task
from oc.core.errors import Reason
from oc.runtime.reasons import RuntimeReason as R
from oc.runtime.scientific_tools import PublicToolPolicy, dispatch_public_tools, verify_public_tools
from oc.runtime.streaming import Finished, Proposed, Started, ToolProposal, collect
from oc_testing import FIXTURES, Case


class Tools(Case):
    def setUp(self) -> None:
        self.proposals = (
            ToolProposal(
                "formal.evaluate",
                canonical_bytes(
                    load_file(FIXTURES / "formal" / "math" / "rational.json"),
                ),
            ),
            ToolProposal(
                "consensus.change",
                canonical_bytes(
                    {
                        "synthetic": True,
                        "before": ["a", "b", "c"],
                        "after": ["d", "e", "f"],
                    }
                ),
            ),
            ToolProposal(
                "systems.count",
                canonical_bytes(
                    load_file(FIXTURES / "systems" / "case-tie-with-order.json"),
                ),
            ),
        )
        self.names = [proposal.name for proposal in self.proposals]
        document: dict[str, Any] = load_file(FIXTURES / "core" / "supported" / "task.json")
        document["source_refs"] = []
        document["requested_tools"] = self.names
        document["budget"]["max_tool_calls"] = len(self.proposals)
        self.task = Task.from_dict(document, known_tools=self.names)
        self.policy = PublicToolPolicy(
            self.task.digest,
            "git:" + "1" * 40,
            frozenset((item.name, digest_bytes(item.arguments)) for item in self.proposals),
        )

    def test_scoped_model_proposals_replay_through_scientific_verification(self) -> None:
        events = [Started("synthetic-session", 4)]
        events.extend(
            Proposed("synthetic-session", item.name, item.decode_arguments())
            for item in self.proposals
        )
        events.append(Finished("synthetic-session", 1))
        reply = collect(
            events,
            session_id="synthetic-session",
            prompt_tokens=4,
            output_limit=1,
            count_tokens=lambda _: 1,
            tools=self.policy.scope(self.task),
            cancel=lambda: False,
        )
        found = dispatch_public_tools(self.task, self.policy, reply.proposals)
        self.assertTrue(verify_public_tools(self.task, self.policy, reply.proposals, list(found)))
        self.assertEqual(found[0]["result"]["value"], "3/2")
        self.assertEqual(found[1]["result"]["direct_change"], "UNSAFE")
        self.assertEqual(found[2]["basis"], "SYNTHETIC_TOOL_RESULT")
        self.assertEqual(found, dispatch_public_tools(self.task, self.policy, self.proposals))

    def test_recomputing_digest_cannot_make_a_false_tool_result_true(self) -> None:
        original = list(dispatch_public_tools(self.task, self.policy, self.proposals))
        false = {key: value for key, value in original[0].items() if key != "receipt_digest"}
        false["result"] = false["result"] | {"value": "invented"}
        false["result_digest"] = digest_bytes(canonical_bytes(false["result"]))
        false["receipt_digest"] = digest_object("runtime.public_tool_result", false)
        self.assertFalse(
            verify_public_tools(
                self.task,
                self.policy,
                self.proposals,
                [false, *original[1:]],
            )
        )

    def test_unadmitted_changed_arguments_and_tool_budget_are_refused(self) -> None:
        bad = ToolProposal(
            "consensus.change",
            canonical_bytes({"synthetic": True, "before": ["a"], "after": ["a"]}),
        )
        self.assertReason(
            R.RUNTIME_TOOL_BLOCKED,
            dispatch_public_tools,
            self.task,
            self.policy,
            (bad,),
        )
        self.assertReason(
            R.RUNTIME_TOOL_BLOCKED,
            dispatch_public_tools,
            self.task,
            self.policy,
            (*self.proposals, self.proposals[0]),
        )
        self.assertReason(
            R.RUNTIME_TOOL_BLOCKED,
            dispatch_public_tools,
            replace(self.task, policy_revision=digest_bytes(b"new policy")),
            self.policy,
            self.proposals,
        )

    def test_even_admitted_arguments_cannot_expand_schema_or_load_files(self) -> None:
        changed = ToolProposal(
            "consensus.change",
            canonical_bytes(
                {
                    "synthetic": True,
                    "before": ["a"],
                    "after": ["a"],
                    "path": "/private/file",
                }
            ),
        )
        policy = replace(
            self.policy,
            approved_calls=frozenset(
                {
                    (changed.name, digest_bytes(changed.arguments)),
                }
            ),
        )
        self.assertReason(
            Reason.SCHEMA_INVALID,
            dispatch_public_tools,
            self.task,
            policy,
            (changed,),
        )

    def test_deadline_is_checked_before_and_after_a_bounded_call(self) -> None:
        limit = self.task.budget.max_wall_ms / 1000
        with patch("oc.runtime.scientific_tools.time.monotonic", side_effect=[10, 10, 11 + limit]):
            self.assertReason(
                R.RUNTIME_TOOL_DEADLINE,
                dispatch_public_tools,
                self.task,
                self.policy,
                self.proposals,
            )
