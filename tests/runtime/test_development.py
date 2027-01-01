"""Loopback HTTP contract tests. The peer sends invented protocol frames."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from unittest.mock import patch

from oc.core.canonical import digest_bytes
from oc.core.interfaces import HumanDecision
from oc.runtime.adapters import InferenceRequest
from oc.runtime.artifacts import check_record
from oc.runtime.development import LocalDevelopment, run_public_development
from oc.runtime.reasons import RuntimeReason as R
from oc.runtime.scheduling import discover
from oc_testing import Case, write_tree
from router.bundles import card
from runtime.scheduling_fixtures import NOW, artifact, capability

PROMPT = "Invented public question"
ALIAS = "invented-model"
EXPIRY = "2026-03-04T00:00:00Z"


def stream(*, model: str = ALIAS, prompt: int = 3, ending: bytes = b"data: [DONE]\n\n") -> bytes:
    common = {"id": "test-exchange", "model": model}
    frames = (
        {"choices": [{"index": 0, "text": "Synthetic", "finish_reason": None}]},
        {"choices": [{"index": 0, "text": " reply", "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": prompt, "completion_tokens": 2}},
    )
    return (
        b"".join(b"data: " + json.dumps(common | frame).encode() + b"\n\n" for frame in frames)
        + ending
    )


@dataclass
class Registry:
    held: list[HumanDecision]

    def decisions(self, subject_digest: str, as_of: str) -> list[HumanDecision]:
        return self.held


@contextmanager
def peer(
    payload: bytes,
    *,
    status: int = 200,
    wait: threading.Event | None = None,
    connected: threading.Event | None = None,
) -> Iterator[tuple[int, list[tuple[str, dict[str, Any]]]]]:
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            data = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, json.loads(data)))
            if connected is not None:
                connected.set()
            if wait is not None and not wait.wait(3):
                return
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                self.wfile.write(payload)
            except BrokenPipeError:
                pass

        def log_message(self, format: str, *args: Any) -> None:
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            yield server.server_port, received
        finally:
            if wait is not None:
                wait.set()
            server.shutdown()
            worker.join()


class Development(Case):
    def setUp(self) -> None:
        self.model = artifact()
        self.capabilities = capability(self.model)
        self.directory = self.tempdir()
        write_tree(
            self.directory, {row["path"]: row["path"].encode() for row in self.model["files"]}
        )
        self.card = card(
            "invented-model",
            runtime="llama.cpp",
            accelerator="cpu",
            artifact={
                "repository": self.model["source"]["repository"],
                "revision": self.model["source"]["revision"],
                "digest": check_record(self.model),
                "tokenizer_revision": self.model["tokenizer"]["revision"],
                "template_digest": digest_bytes(b"template.jinja"),
            },
            quantization=self.model["quantization"],
            license={"id": "fixture", "text_digest": digest_bytes(b"LICENSE")},
        )
        self.request = InferenceRequest(PROMPT, 4)
        self.cancel = threading.Event()

    def approval(self, settings: LocalDevelopment) -> HumanDecision:
        known = discover(self.model, self.capabilities, as_of=NOW)
        scope = settings.scope(
            self.request,
            artifact_digest=known.artifact_digest,
            capability_digest=known.metadata_digest,
        )
        return HumanDecision(
            digest_bytes(b"invented approval"),
            scope,
            "generation_activation",
            "release_owner",
            "test-owner",
            NOW,
            EXPIRY,
        )

    def run_at(self, settings: LocalDevelopment, reviews: Registry, **overrides: Any) -> Any:
        inputs = {
            "artifact": self.model,
            "artifact_directory": self.directory,
            "card": self.card,
            "metadata": self.capabilities,
            "reviews": reviews,
            "as_of": NOW,
            "count_tokens": lambda text: len(text.split()),
            "cancel": self.cancel,
        }
        return run_public_development(settings, self.request, **(inputs | overrides))

    def test_scoped_public_exchange_with_replayable_redacted_receipt(self) -> None:
        with peer(stream()) as (port, seen):
            settings = LocalDevelopment(port, ALIAS, 1000)
            registry = Registry([self.approval(settings)])
            first = self.run_at(settings, registry)
            self.assertEqual(self.run_at(settings, registry), first)
            self.assertEqual(first.text, "Synthetic reply")
            self.assertNotIn(PROMPT, str(first.receipt))
            self.assertEqual(first.receipt["output_tokens"], 2)
            self.assertEqual([path for path, _ in seen], ["/v1/completions"] * 2)
            self.assertEqual(seen[0][1]["prompt"], PROMPT)
            self.assertTrue(seen[0][1]["stream_options"]["include_usage"])

    def test_approval_scope_role_and_expiry_precede_io(self) -> None:
        settings = LocalDevelopment(55555, ALIAS, 1000)
        allowed = self.approval(settings)
        with patch("oc.runtime.development.HTTPConnection") as conn:
            for held in (
                [],
                [replace(allowed, expires=NOW)],
                [replace(allowed, role="operator")],
                [replace(allowed, subject_digest=digest_bytes(b"another prompt"))],
            ):
                self.assertReason(R.RUNTIME_LIVE_DISABLED, self.run_at, settings, Registry(held))
            conn.assert_not_called()

    def test_artifacts_capability_and_prompt_context_checked_before_io(self) -> None:
        settings = LocalDevelopment(55555, ALIAS, 1000)
        registry = Registry([self.approval(settings)])
        with patch("oc.runtime.development.HTTPConnection") as conn:
            self.assertReason(
                R.RUNTIME_CONTEXT_EXCEEDED,
                self.run_at,
                settings,
                registry,
                count_tokens=lambda _: 32768,
            )
            self.assertReason(
                R.RUNTIME_CAPABILITY_STALE,
                self.run_at,
                settings,
                registry,
                as_of="2026-04-04T00:00:00Z",
            )
            (self.directory / "model.gguf").write_bytes(b"changed")
            self.assertReason(R.RUNTIME_ARTIFACT_INVALID, self.run_at, settings, registry)
            conn.assert_not_called()

    def test_refuses_wrong_model_truncation_or_missing_terminal(self) -> None:
        variants = (
            (stream(model="another"), R.RUNTIME_RESPONSE_INVALID),
            (stream(prompt=2), R.RUNTIME_PROMPT_ALTERED),
            (
                stream().replace(b'{"id":', b'{"model":"duplicate","id":', 1),
                R.RUNTIME_STREAM_INVALID,
            ),
            (stream(ending=b""), R.RUNTIME_OUTPUT_INCOMPLETE),
            (
                stream().replace(b'finish_reason": "stop', b'finish_reason": "length'),
                R.RUNTIME_OUTPUT_INCOMPLETE,
            ),
        )
        for payload, reason in variants:
            with peer(payload) as (port, _):
                settings = LocalDevelopment(port, ALIAS, 1000)
                self.assertReason(
                    reason, self.run_at, settings, Registry([self.approval(settings)])
                )

    def test_redirect_is_refused_without_another_request(self) -> None:
        with peer(stream(), status=302) as (port, seen):
            settings = LocalDevelopment(port, ALIAS, 1000)
            self.assertReason(
                R.RUNTIME_RESPONSE_INVALID,
                self.run_at,
                settings,
                Registry([self.approval(settings)]),
            )
            self.assertEqual(len(seen), 1)

    def test_expired_activation_during_setup_never_opens_socket(self) -> None:
        settings = LocalDevelopment(55555, ALIAS, 1000)
        soon = replace(self.approval(settings), expires="2026-03-03T00:00:01Z")
        with (
            patch("oc.runtime.development.time.monotonic", side_effect=[10.0, 12.0]),
            patch("oc.runtime.development.HTTPConnection") as conn,
        ):
            self.assertReason(R.RUNTIME_LIVE_DISABLED, self.run_at, settings, Registry([soon]))
            conn.assert_not_called()

    def test_total_deadline_and_cancellation_interrupt_blocked_read(self) -> None:
        for cancel_early, timeout, reason in (
            (False, 250, R.RUNTIME_TIMEOUT),
            (True, 1500, R.RUNTIME_CANCELLED),
        ):
            connected = threading.Event()
            with peer(stream(), wait=threading.Event(), connected=connected) as (port, _):
                settings = LocalDevelopment(port, ALIAS, timeout)
                self.cancel.clear()
                interrupter = None
                if cancel_early:

                    def cancel_on_connection(ready: threading.Event = connected) -> None:
                        if ready.wait(1):
                            self.cancel.set()

                    interrupter = threading.Thread(target=cancel_on_connection)
                    interrupter.start()
                try:
                    self.assertReason(
                        reason, self.run_at, settings, Registry([self.approval(settings)])
                    )
                finally:
                    if interrupter:
                        interrupter.join()
