import unittest
from dataclasses import replace
from typing import Any

from oc.core.canonical import digest_bytes, pretty
from oc.core.contracts import SourceRef
from oc.core.errors import Reason
from oc.core.paths import line_span
from oc.runtime.adapters import (
    ADAPTERS,
    Capability,
    Fake,
    InferenceRequest,
    InferenceResult,
    MlxLm,
    count_words,
    infer,
    parse_completion,
)
from oc.runtime.artifacts import check_record, verify_files
from oc.runtime.chunks import chunk_source
from oc.runtime.hardware import Accelerator, Hardware
from oc_testing import Case, run_cli, write_tree
from router.bundles import card as router_card

CAPABILITY = Capability(10, 4, frozenset({"text"}), frozenset({"citations"}), 1000)


class Inference(Case):
    def infer(self, prompt: str = "one two", adapter: Any = None, **options: Any) -> Any:
        output = options.pop("output", 4)
        capability = options.pop("capability", CAPABILITY)
        memory = options.pop("memory", 1000)
        hardware = options.pop("hardware", None)
        return infer(
            adapter or Fake({"one two": "a cited answer"}),
            InferenceRequest(prompt, output, **options),
            capability,
            count_tokens=count_words,
            available_memory_bytes=memory,
            hardware=hardware,
        )

    def test_answer_and_abstention(self) -> None:
        result = self.infer()
        self.assertEqual(result, InferenceResult("a cited answer", 2, 3))
        self.assertEqual(self.infer("unknown question").text, "NO_DECISION")
        self.assertEqual(self.infer(), result)

    def test_missing_runtime(self) -> None:
        self.assertReason("RUNTIME_UNAVAILABLE", self.infer, adapter=Fake(present=False))

    def test_context_boundary(self) -> None:
        self.infer("x " * 6)
        self.assertReason("RUNTIME_CONTEXT_EXCEEDED", self.infer, "x " * 7)
        self.assertReason("RUNTIME_CONTEXT_EXCEEDED", self.infer, output=5)
        self.assertReason("RUNTIME_CONTEXT_EXCEEDED", self.infer, output=0)

    def test_refused_before_sending(self) -> None:
        def limits(context: int | None, memory: int | None) -> Capability:
            return Capability(context, 4, CAPABILITY.modalities, frozenset(), memory)

        for code, options in (
            ("RUNTIME_MODALITY_UNSUPPORTED", {"modalities": frozenset({"text", "image"})}),
            ("RUNTIME_CAPABILITY_UNSUPPORTED", {"features": frozenset({"code"})}),
            ("RUNTIME_MEMORY_UNAVAILABLE", {"memory": 999}),
            ("RUNTIME_MEMORY_UNAVAILABLE", {"memory": None}),
            ("RUNTIME_MEMORY_UNAVAILABLE", {"capability": limits(10, None)}),
            ("RUNTIME_CONTEXT_UNKNOWN", {"capability": limits(None, 1)}),
        ):
            with self.subTest(code=code):
                self.assertReason(code, self.infer, **options)

    def test_device_memory_and_compatibility(self) -> None:
        cuda = replace(CAPABILITY, accelerator=Accelerator.CUDA)
        self.assertReason("RUNTIME_ACCELERATOR_UNAVAILABLE", self.infer, capability=cuda)
        self.assertReason(
            "RUNTIME_ACCELERATOR_UNAVAILABLE",
            self.infer,
            capability=cuda,
            hardware=Hardware(Accelerator.METAL, 2000),
        )
        self.assertReason(
            "RUNTIME_MEMORY_UNAVAILABLE",
            self.infer,
            capability=cuda,
            hardware=Hardware(Accelerator.CUDA, None),
        )
        self.assertEqual(
            self.infer(capability=cuda, hardware=Hardware(Accelerator.CUDA, 1000)).output_tokens, 3
        )

    def test_a_fake_backend_cannot_report_unbudgeted_output(self) -> None:
        class BadBackend(Fake):
            def generate(self, request: InferenceRequest) -> InferenceResult:
                return InferenceResult("untrusted", 2, request.max_output_tokens + 1)

        self.assertReason("RUNTIME_RESPONSE_INVALID", self.infer, adapter=BadBackend())
        for count in (-1, True):
            self.assertReason(
                "RUNTIME_RESPONSE_INVALID",
                infer,
                Fake(),
                InferenceRequest("x", 1),
                CAPABILITY,
                count_tokens=lambda _, measured=count: measured,
                available_memory_bytes=1000,
            )

    def test_silent_truncation_is_detected(self) -> None:
        class Truncating(Fake):
            def generate(self, request: InferenceRequest) -> InferenceResult:
                shorter = InferenceRequest(request.prompt.split()[0], request.max_output_tokens)
                return super().generate(shorter)

        self.assertReason("RUNTIME_PROMPT_ALTERED", self.infer, adapter=Truncating())

    def test_unfinished_output(self) -> None:
        self.assertReason("RUNTIME_OUTPUT_INCOMPLETE", self.infer, output=2)

    def test_malformed_replies(self) -> None:
        usage = {"prompt_tokens": 1, "completion_tokens": 1}
        good = {"text": "x", "finish_reason": "stop"}
        parse_completion({"choices": [good], "usage": usage})
        for document in (
            {}, None, [], {"choices": [], "usage": usage}, {"choices": [good]},
            {"choices": [good, good], "usage": usage},
            {"choices": [good | {"text": None}], "usage": usage},
            {"choices": [good], "usage": usage | {"prompt_tokens": True}},
            {"choices": [good], "usage": usage | {"completion_tokens": -1}},
        ):  # fmt: skip
            self.assertReason("RUNTIME_RESPONSE_INVALID", parse_completion, document)
        self.assertReason(
            "RUNTIME_PROMPT_ALTERED",
            parse_completion,
            {"choices": [good], "usage": usage, "truncated": True},
        )

    def test_real_adapters_never_run(self) -> None:
        for adapter in ADAPTERS:
            with self.subTest(adapter=adapter.id):
                self.assertReason(
                    "RUNTIME_LIVE_DISABLED", adapter.generate, InferenceRequest("x", 1)
                )

    def test_launch_plans(self) -> None:
        for adapter in ADAPTERS:
            plan = adapter.plan_launch("/models/demo", context_tokens=4096, sessions=2, port=8081)
            text = " ".join(plan.argv)
            with self.subTest(adapter=adapter.id):
                self.assertIn("--host 127.0.0.1", text)
                self.assertNotIn("remote-code", text)
                self.assertNotIn("0.0.0.0", text)  # noqa: S104
                self.assertTrue(plan.after_start)
                offline = plan.env.get("HF_HUB_OFFLINE") == "1" or "--offline" in plan.argv
                self.assertTrue(offline)
        self.assertEqual(MlxLm.REQUEST_MODEL, "default_model")

    def test_launch_targets_are_explicit_and_local(self) -> None:
        expected = (Accelerator.METAL, Accelerator.CPU, Accelerator.CUDA)
        for adapter, target in zip(ADAPTERS, expected, strict=True):
            options = {"context_tokens": 4096, "sessions": 1, "port": 8888}
            self.assertEqual(adapter.plan_launch("/models/demo", **options).accelerator, target)
            self.assertReason("RUNTIME_LAUNCH_INVALID", adapter.plan_launch, "org/model", **options)
            self.assertReason(
                "RUNTIME_LAUNCH_INVALID",
                adapter.plan_launch,
                "/models/demo",
                **(options | {"port": 65536}),
            )
        self.assertReason(
            "RUNTIME_ACCELERATOR_UNAVAILABLE",
            ADAPTERS[0].plan_launch,
            "/models/demo",
            context_tokens=10,
            sessions=1,
            port=8001,
            accelerator=Accelerator.CUDA,
        )

    def test_llama_context_is_per_session(self) -> None:
        plan = ADAPTERS[1].plan_launch("/m.gguf", context_tokens=4096, sessions=2, port=1)
        self.assertEqual(plan.argv[plan.argv.index("--ctx-size") + 1], "8192")

    def test_text_stays_out_of_logs(self) -> None:
        self.assertNotIn("canary", repr(InferenceRequest("canary", 1)))
        self.assertNotIn("canary", repr(InferenceResult("canary", 1, 1)))


class Chunks(Case):
    def source(self, data: bytes) -> SourceRef:
        return SourceRef(
            "s", "onconsensus", "repository_file", "onConsensus/synthetic", "fixture:x", "a.txt",
            digest_bytes(data), "public",
        )  # fmt: skip

    def chunk(self, data: bytes, limit: int) -> Any:
        return chunk_source(self.source(data), data, max_tokens=limit, count_tokens=count_words)

    def test_every_line_is_cited_exactly_once(self) -> None:
        data = "one two\n\nthree four five\r\nsix\né ü\nseven eight nine ten\n".encode()
        for limit in range(4, 20):
            chunks = self.chunk(data, limit)
            spans = [c.support.locator for c in chunks]
            lines = [n for s in spans for n in range(s.start_line, s.end_line + 1)]
            self.assertEqual(lines, list(range(1, 7)))
            for chunk in chunks:
                span = line_span(
                    data, chunk.support.locator.start_line, chunk.support.locator.end_line
                )
                self.assertEqual(digest_bytes(span), chunk.support.locator.span_digest)
                self.assertEqual(span.decode(), chunk.text)
                self.assertLessEqual(count_words(chunk.text), limit)
        self.assertEqual(len(self.chunk(data, 20)), 1)
        self.assertEqual(self.chunk(b"", 5), ())

    def test_refusals(self) -> None:
        self.assertReason("RUNTIME_LINE_TOO_LONG", self.chunk, b"a b c d\n", 3)
        self.assertReason(Reason.LOCATOR_INVALID, self.chunk, b"\xff\n", 3)
        other = self.source(b"other")
        self.assertReason(
            Reason.DIGEST_MISMATCH,
            chunk_source, other, b"x", max_tokens=9, count_tokens=count_words,
        )  # fmt: skip


FILES = {
    "model.gguf": b"synthetic, not a model",
    "tokenizer.json": b"{}",
    "template.jinja": b"{{ x }}",
    "LICENSE": b"synthetic licence",
}


def record(**changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "card_id": "fake-local",
        "format": "gguf",
        "source": {
            "repository": "synthetic/demo",
            "revision": "0" * 40,
            "model_card_digest": digest_bytes(b"card"),
        },
        "tokenizer": {"revision": "0" * 40, "files": ["tokenizer.json"]},
        "template": {"path": "template.jinja"},
        "quantization": {"method": "synthetic", "bits": 4},
        "license": {"id": "synthetic", "path": "LICENSE"},
        "files": [
            {"path": path, "digest": digest_bytes(data), "size": len(data)}
            for path, data in FILES.items()
        ],
    } | changes


class Artifacts(Case):
    def test_explicit_missing_card_is_refused_by_command(self) -> None:
        root = self.tempdir()
        files = root / "model"
        write_tree(files, FILES)
        manifest, card_file = root / "manifest.json", root / "card.json"
        manifest.write_text(pretty(record()), encoding="utf-8")
        card_file.write_text("null", encoding="utf-8")
        status, response = run_cli(
            "capacity", "verify-artifact", str(manifest), str(files), "--card", str(card_file)
        )
        self.assertEqual(status, 3)
        self.assertIn("RUNTIME_ARTIFACT_INVALID", str(response))

    def test_card_pins_the_exact_tokenizer_template_and_license(self) -> None:
        snapshot = record()
        root = self.tempdir()
        write_tree(root, FILES)
        pinned = router_card(
            runtime="llama.cpp",
            accelerator="cpu",
            artifact={
                "repository": snapshot["source"]["repository"],
                "revision": "0" * 40,
                "digest": check_record(snapshot),
                "tokenizer_revision": "0" * 40,
                "template_digest": digest_bytes(FILES["template.jinja"]),
            },
            quantization=snapshot["quantization"],
            license={"id": "synthetic", "text_digest": digest_bytes(FILES["LICENSE"])},
        )
        self.assertEqual(verify_files(root, snapshot, card=pinned), pinned["artifact"]["digest"])
        for key, value in (
            ("template_digest", digest_bytes(b"other")),
            ("tokenizer_revision", "1" * 40),
        ):
            changed = pinned | {"artifact": pinned["artifact"] | {key: value}}
            self.assertReason(
                "RUNTIME_ARTIFACT_INVALID", verify_files, root, snapshot, card=changed
            )

    def test_exact_files(self) -> None:
        root = self.tempdir()
        write_tree(root, FILES)
        self.assertEqual(verify_files(root, record()), check_record(record()))
        write_tree(root, {"extra.json": b"{}"})
        self.assertReason("RUNTIME_ARTIFACT_INVALID", verify_files, root, record())
        (root / "extra.json").unlink()
        write_tree(root, {"tokenizer.json": b"[]"})
        self.assertReason("RUNTIME_ARTIFACT_INVALID", verify_files, root, record())
        (root / "tokenizer.json").unlink()
        self.assertReason("RUNTIME_ARTIFACT_INVALID", verify_files, root, record())
        (root / "tokenizer.json").symlink_to(root / "model.gguf")
        self.assertReason("RUNTIME_ARTIFACT_INVALID", verify_files, root, record())

    def test_records(self) -> None:
        files = record()["files"]
        size = {"digest": digest_bytes(b""), "size": 0}
        for changes in (
            {"files": files + files[:1]},
            {"files": files[:1]},
            {"files": files[1:]},
            {"files": [*files, {"path": "modeling_demo.py"} | size]},
            {"files": [*files, {"path": "pytorch_model.BIN"} | size]},
        ):
            self.assertReason("RUNTIME_ARTIFACT_INVALID", check_record, record(**changes))
        self.assertReason(
            Reason.SCHEMA_INVALID, check_record, record(license={"id": None, "path": "LICENSE"})
        )
        self.assertReason(
            "RUNTIME_ARTIFACT_INVALID",
            check_record,
            record(
                license={"id": "synthetic", "path": "license.py"},
                files=files + [{"path": "license.py"} | size],
            ),
        )


if __name__ == "__main__":
    unittest.main()
