"""Allocate a complete local prompt and retain exact authorized citations."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from oc.core.canonical import digest_bytes, pretty
from oc.core.contracts import SourceRef, Support, Task, parse_time
from oc.core.errors import OcError, Reason
from oc.core.interfaces import Action, RightsEvaluator, RightsResult, SourceResolver
from oc.core.paths import line_span
from oc.runtime.reasons import RuntimeReason as R


@dataclass(frozen=True, slots=True)
class Evidence:
    source: SourceRef
    support: Support


@dataclass(frozen=True, slots=True)
class PromptContext:
    prompt: str = field(repr=False)
    prompt_tokens: int
    reserved_output_tokens: int
    citations: tuple[Evidence, ...]


def build_context(
    task: Task,
    instruction: str,
    citations: Sequence[Evidence],
    *,
    rights: RightsEvaluator,
    resolver: SourceResolver,
    render: Callable[[str], str],
    count_tokens: Callable[[str], int],
    context_tokens: int,
    output_tokens: int,
) -> PromptContext:
    """Check all rights before opening any source and count the fully rendered prompt."""
    if (
        type(context_tokens) is not int
        or type(output_tokens) is not int
        or not (0 < output_tokens <= context_tokens)
    ):
        raise OcError(R.RUNTIME_CONTEXT_EXCEEDED, "the input and output budget is invalid")
    now = parse_time(task.as_of)
    permitted = {source.source_id: source for source in task.source_refs}
    for citation in citations:
        source, support = citation.source, citation.support
        if permitted.get(source.source_id) != source or support.source_id != source.source_id:
            raise OcError(R.RUNTIME_EVIDENCE_BLOCKED, "the citation is outside the task snapshot")
        # A SourceResolver reads the whole file even when only a span is used.
        for span in (None, support.locator):
            decision = rights.evaluate(
                source,
                span,
                Action.RETRIEVE_LOCAL,
                task.actor_role,
                task.as_of,
                task.policy_revision,
            )
            if (
                decision.result is not RightsResult.ALLOW
                or decision.policy_revision != task.policy_revision
                or decision.expires is not None
                and parse_time(decision.expires) <= now
            ):
                raise OcError(
                    R.RUNTIME_EVIDENCE_BLOCKED, "current local evidence rights are required"
                )

    data: dict[SourceRef, bytes] = {}
    sections = []
    for citation in citations:
        source, locator = citation.source, citation.support.locator
        if source not in data:
            raw = resolver.read(source)
            if digest_bytes(raw) != source.digest:
                raise OcError(Reason.DIGEST_MISMATCH, "source bytes differ from the task snapshot")
            data[source] = raw
        exact = line_span(data[source], locator.start_line, locator.end_line)
        if digest_bytes(exact) != locator.span_digest:
            raise OcError(Reason.DIGEST_MISMATCH, "citation bytes differ from the recorded locator")
        try:
            content = exact.decode("utf-8")
        except UnicodeDecodeError:
            raise OcError(Reason.LOCATOR_INVALID, "citation is not UTF-8") from None
        sections.append(
            {
                "source": source.to_dict(),
                "locator": locator.to_dict(),
                "untrusted_text": content,
            }
        )
    # The supplied renderer and tokenizer belong to the pinned model artifact.
    prompt = render(pretty({"instruction": instruction, "evidence": sections}))
    tokens = count_tokens(prompt)
    if type(tokens) is not int or tokens < 0:
        raise OcError(R.RUNTIME_RESPONSE_INVALID, "the tokenizer returned an invalid count")
    if tokens + output_tokens > min(context_tokens, task.budget.max_tokens):
        raise OcError(R.RUNTIME_CONTEXT_EXCEEDED, "the rendered prompt exceeds the budget")
    return PromptContext(prompt, tokens, output_tokens, tuple(citations))
