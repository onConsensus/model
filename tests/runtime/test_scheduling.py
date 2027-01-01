"""Offline local planning, exact context and stream boundary regressions."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from typing import Any
from unittest.mock import patch

from core.test_schema import valid_task
from oc.core.canonical import canonical_bytes, digest_bytes, pretty
from oc.core.contracts import Locator, SourceRef, Support, Task
from oc.core.errors import Reason
from oc.core.extensions import Tool
from oc.core.interfaces import RightsDecision, RightsResult
from oc.runtime.adapters import Capability, Fake, InferenceRequest, count_words
from oc.runtime.context import Evidence, build_context
from oc.runtime.reasons import RuntimeReason as R
from oc.runtime.scheduling import discover, review_launch, schedule
from oc.runtime.streaming import (
    Delta,
    Finished,
    Proposed,
    Started,
    ToolScope,
    collect,
    mock_stream,
)
from oc.runtime.streaming import (
    Event as StreamEvent,
)
from oc.runtime.study import plan_study
from oc_testing import Case, read_tree, run_cli
from runtime.scheduling_fixtures import (
    NOW,
    ROOT,
    artifact,
    capability,
    documents,
    job,
    protocol,
    request,
)


class Scheduling(Case):
    def test_exact_memory_arithmetic_and_uniform_slots(self) -> None:
        record = artifact()
        metadata = capability(record)
        found = discover(record, metadata, as_of=NOW).to_dict()
        self.assertEqual(found["memory"]["weight_bytes"], 4_100_000_000)
        self.assertEqual(found["memory"]["kv_token_bytes"], 131_072)
        ask = request(job("a", input_tokens=1025, output_tokens=1), job("b", input_tokens=4095))
        plan = schedule(record, metadata, ask)
        (wave,) = plan["waves"]
        self.assertEqual(wave["slot_tokens"], 4607)
        self.assertEqual(wave["allocated_tokens"], 9214)
        self.assertEqual(wave["jobs"][0]["kv_bytes"], 1056 * 131_072)
        self.assertEqual(wave["reserved_bytes"], 4_300_000_000 + 2 * (4608 * 131_072 + 50_000_000))
        self.assertFalse(plan["authorizes_execution"])
        ask["jobs"].reverse()
        self.assertEqual(plan, schedule(record, metadata, ask))

    def test_pressure_refusal_and_workload_order(self) -> None:
        model = artifact()
        spec = capability(model, available_bytes=5_200_000_000)
        ask = request(
            job("z", "document_retrieval", output_tokens=0),
            job("u", "code_reasoning"),
            job("t", "mathematical_reasoning"),
            job("s"),
            job("r"),
            job("w", input_tokens=6000),
        )
        result = schedule(model, spec, ask)
        self.assertEqual(result["exact_retrieval"], ["z"])
        self.assertEqual(
            [w["workload"] for w in result["waves"]],
            [
                "scientific_explanation",
                "scientific_explanation",
                "mathematical_reasoning",
                "code_reasoning",
            ],
        )
        self.assertEqual(
            result["refused"], [{"job_id": "w", "reason_codes": [R.RUNTIME_MEMORY_UNAVAILABLE]}]
        )
        self.assertTrue(
            all(w["reserved_bytes"] <= spec["available_bytes"] for w in result["waves"])
        )

    def test_cpu_metal_and_cuda_with_separate_pools(self) -> None:
        for device, backend, fmt, method, pool in (
            ("cpu", "llama.cpp", "gguf", "q4_k_m", "system"),
            ("metal", "mlx-lm", "mlx", "affine", "unified"),
            ("cuda", "vllm", "safetensors", "awq", "vram"),
        ):
            with self.subTest(target=device):
                model = artifact(fmt, method)
                spec = capability(model, backend=backend, accelerator=device, pool_id=device)
                found = discover(model, spec, as_of=NOW)
                self.assertEqual((found.reasons, found.to_dict()["pool_kind"]), ((), pool))
                chosen = schedule(model, spec, request(job("a")))
                path = "/models/invented.gguf" if fmt == "gguf" else "/models/invented"
                with patch("oc.runtime.adapters._Server.generate", side_effect=AssertionError):
                    launch = review_launch(chosen, path, wave_index=0, port=9090)
                self.assertIn("127.0.0.1", launch["argv"])
                self.assertFalse(launch["authorizes_execution"])
                if device == "cuda":
                    self.assertIn("safetensors", launch["argv"])

    def test_unknown_stale_and_incompatible_are_refusals(self) -> None:
        model = artifact()
        for overrides, reason in (
            ({"layout": None}, R.RUNTIME_MEMORY_UNKNOWN),
            ({"available_bytes": None}, R.RUNTIME_MEMORY_UNAVAILABLE),
            ({"build_digest": None}, R.RUNTIME_UNAVAILABLE),
            ({"valid_until": "2026-03-02T00:00:00Z"}, R.RUNTIME_CAPABILITY_STALE),
            ({"backend": "mlx-lm"}, R.RUNTIME_ACCELERATOR_UNAVAILABLE),
        ):
            with self.subTest(overrides=overrides):
                result = schedule(model, capability(model, **overrides), request(job("a")))
                self.assertEqual(result["waves"], [])
                self.assertIn(reason, result["refused"][0]["reason_codes"])
        unknown = artifact(method="invented-quantization")
        self.assertIn(
            R.RUNTIME_QUANTIZATION_UNSUPPORTED,
            discover(unknown, capability(unknown), as_of=NOW).reasons,
        )
        self.assertReason(
            R.RUNTIME_ARTIFACT_INVALID, discover, model, capability(unknown), as_of=NOW
        )
        self.assertReason(
            R.RUNTIME_PLANNING_INVALID,
            schedule,
            model,
            capability(model),
            request(job("repeat"), job("repeat")),
        )

    def test_planned_launch_requires_exact_report_and_format(self) -> None:
        model = artifact()
        plan = schedule(model, capability(model), request(job("a")))
        self.assertReason(
            R.RUNTIME_LAUNCH_INVALID,
            review_launch,
            plan,
            "/models/a.safetensors",
            wave_index=0,
            port=9090,
        )
        plan["waves"][0]["slot_tokens"] += 1
        self.assertReason(
            R.RUNTIME_PLANNING_INVALID,
            review_launch,
            plan,
            "/models/a.gguf",
            wave_index=0,
            port=9090,
        )

    def test_study_checks_paired_provenance(self) -> None:
        base, reduced = artifact(method="f16", bits=16), artifact()
        study = plan_study(base, reduced, protocol())
        self.assertEqual(len(study["cells"]), 84)
        self.assertEqual(study, plan_study(base, reduced, protocol()))
        self.assertFalse(study["authorizes_execution"])
        reduced["template"]["path"] = "tokenizer.json"
        self.assertReason(R.RUNTIME_PLANNING_INVALID, plan_study, base, reduced, protocol())

    def test_synthetic_fixtures_and_command(self) -> None:
        self.assertEqual(read_tree(ROOT), {k: pretty(v).encode() for k, v in documents().items()})
        args = (
            "capacity",
            "schedule",
            str(ROOT / "artifact.json"),
            str(ROOT / "capability.json"),
            str(ROOT / "request.json"),
        )
        code, result = run_cli(*args)
        self.assertEqual(code, 4)
        self.assertEqual(result["exact_retrieval"], ["retrieve-a"])
        self.assertEqual(run_cli(*args), (code, result))


def task_for(source: SourceRef | None = None) -> Task:
    data = valid_task()
    if source is not None:
        data["source_refs"] = [source.to_dict()]
    data["requested_tools"] = ["retrieve"]
    data["budget"]["max_tokens"] = 1024
    return Task.from_dict(data, known_tools={"retrieve"})


class HeldSource:
    def __init__(self, data: bytes, *, expires: str | None = None) -> None:
        self.data = data
        self.expires = expires
        self.reads = 0

    def read(self, source: SourceRef) -> bytes:
        self.reads += 1
        return self.data

    def evaluate(
        self,
        source: Any,
        span: Any,
        action: Any,
        role: Any,
        as_of: Any,
        revision: str,
    ) -> RightsDecision:
        return RightsDecision(
            RightsResult.ALLOW, revision, digest_bytes(b"fixture"), expires=self.expires
        )


class ContextTests(Case):
    def test_context_retains_revision_and_exact_line_after_rendering(self) -> None:
        raw = b"prefix\nrow 2\r\nrow 3\n"
        source = replace(task_for().source_refs[0], digest=digest_bytes(raw))
        held = HeldSource(raw)
        citation = Evidence(
            source, Support(source.source_id, Locator(2, 2, digest_bytes(b"row 2\r")))
        )
        result = build_context(
            task_for(source),
            "Synthetic question",
            [citation],
            rights=held,
            resolver=held,
            render=lambda body: "SYSTEM HEADER\n" + body,
            count_tokens=count_words,
            context_tokens=1024,
            output_tokens=16,
        )
        self.assertEqual(result.citations, (citation,))
        self.assertIn(source.revision, result.prompt)
        self.assertIn(citation.support.locator.span_digest, result.prompt)
        self.assertEqual(result.prompt_tokens, count_words(result.prompt))
        self.assertNotIn("Synthetic question", repr(result))
        self.assertEqual(held.reads, 1)
        self.assertReason(
            R.RUNTIME_CONTEXT_EXCEEDED,
            build_context,
            task_for(source),
            "question",
            [citation],
            rights=held,
            resolver=held,
            render=lambda body: body,
            count_tokens=count_words,
            context_tokens=16,
            output_tokens=16,
        )

    def test_stale_evidence_rights_prevent_opening_the_source(self) -> None:
        task = task_for()
        source = task.source_refs[0]
        citation = Evidence(source, Support(source.source_id, Locator(1, 1, source.digest)))
        held = HeldSource(b"should not be opened", expires=task.as_of)
        self.assertReason(
            R.RUNTIME_EVIDENCE_BLOCKED,
            build_context,
            task,
            "question",
            [citation],
            rights=held,
            resolver=held,
            render=lambda body: body,
            count_tokens=count_words,
            context_tokens=1024,
            output_tokens=16,
        )
        self.assertEqual(held.reads, 0)


class Streams(Case):
    def collect(self, *events: StreamEvent, scope: ToolScope | None = None):
        return collect(
            events,
            session_id="a",
            prompt_tokens=1,
            output_limit=10,
            count_tokens=count_words,
            cancel=lambda: False,
            tools=scope,
        )

    def test_concurrent_mock_sessions_stay_independent(self) -> None:
        cases = {f"query-{n}": f"answer-{n}" for n in range(32)}
        backend = Fake(cases)
        model = Capability(512, 16, frozenset({"text"}), frozenset(), 1)

        def one(case: str) -> str:
            return mock_stream(
                backend,
                InferenceRequest(case, 16),
                model,
                session_id=case,
                count_tokens=count_words,
                available_memory_bytes=1,
                cancel=lambda: False,
            ).text

        with ThreadPoolExecutor(max_workers=4) as executor:
            actual = tuple(executor.map(one, cases))
        self.assertEqual(actual, tuple(cases.values()))

    def test_merge_and_cancellation(self) -> None:
        result = self.collect(
            Started("a", 1), Delta("a", "ver"), Delta("a", "ified"), Finished("a", 1)
        )
        self.assertEqual(result.text, "verified")
        cancel, closed = Event(), Event()

        def endless() -> Iterator[StreamEvent]:
            try:
                yield Started("a", 1)
                cancel.set()
                yield Delta("a", "temporary")
                raise AssertionError("event after cancellation")
            finally:
                closed.set()

        self.assertReason(
            R.RUNTIME_CANCELLED,
            collect,
            endless(),
            session_id="a",
            prompt_tokens=1,
            output_limit=10,
            count_tokens=count_words,
            cancel=cancel.is_set,
        )
        self.assertTrue(closed.is_set())

    def test_stream_refuses_stale_usage_truncation_and_interleaving(self) -> None:
        for tail, reason in (
            ((Delta("b", "answer"), Finished("a", 1)), R.RUNTIME_STREAM_INVALID),
            ((Delta("a", "unfinished"),), R.RUNTIME_OUTPUT_INCOMPLETE),
            ((Delta("a", "unfinished"), Finished("a", 1, "length")), R.RUNTIME_OUTPUT_INCOMPLETE),
            ((Delta("a", "different"), Finished("a", 2)), R.RUNTIME_RESPONSE_INVALID),
            ((Finished("a", 0), Delta("a", "late")), R.RUNTIME_STREAM_INVALID),
        ):
            with self.subTest(reason=reason):
                self.assertReason(reason, self.collect, Started("a", 1), *tail)
        self.assertReason(R.RUNTIME_PROMPT_ALTERED, self.collect, Started("a", 0), Finished("a", 0))

    def test_proposals_are_structured_read_only_and_task_scoped(self) -> None:
        task = task_for()
        datum = task.source_refs[0].to_dict()
        scope = ToolScope(
            task,
            {"retrieve": Tool("retrieve", "read", "synthetic lookup")},
            {"retrieve": "v1/core/source_ref.schema.json"},
        )
        piece = canonical_bytes({"tool": "retrieve", "arguments": datum}).decode()
        events = (
            Started("a", 1),
            Proposed("a", "retrieve", datum),
            Finished("a", count_words(piece)),
        )
        result = self.collect(*events, scope=scope)
        self.assertEqual(result.proposals[0].decode_arguments(), datum)
        self.assertNotIn(datum["digest"], repr(result))
        self.assertReason(R.RUNTIME_TOOL_BLOCKED, self.collect, *events)
        denied = replace(scope, tools={"retrieve": Tool("retrieve", "propose", "wrong effect")})
        self.assertReason(R.RUNTIME_TOOL_BLOCKED, self.collect, *events, scope=denied)
        self.assertReason(
            Reason.SCHEMA_INVALID,
            self.collect,
            Started("a", 1),
            Proposed("a", "retrieve", {"bad": True}),
            Finished("a", 1),
            scope=scope,
        )
