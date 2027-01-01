"""Split a source to fit a context without losing where each line came from."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from oc.core.canonical import digest_bytes
from oc.core.contracts import Locator, SourceRef, Support
from oc.core.errors import OcError, Reason
from oc.runtime.reasons import RuntimeReason as R


@dataclass(frozen=True, slots=True)
class Chunk:
    """`support` cites exactly these lines, ready for a Receipt assertion."""

    support: Support
    text: str = field(repr=False)


def chunk_source(
    source: SourceRef, data: bytes, *, max_tokens: int, count_tokens: Callable[[str], int]
) -> tuple[Chunk, ...]:
    """Consecutive whole-line chunks that together hold every line once.

    A line that cannot fit is refused rather than cut.
    """
    if digest_bytes(data) != source.digest:
        raise OcError(Reason.DIGEST_MISMATCH, "content differs from the reference")
    try:
        lines = data.decode("utf-8").split("\n")
    except UnicodeDecodeError:
        raise OcError(Reason.LOCATOR_INVALID, "not a UTF-8 text source") from None
    if lines[-1] == "":
        lines.pop()

    if type(max_tokens) is not int or max_tokens < 1:
        raise OcError(R.RUNTIME_CONTEXT_EXCEEDED, "the chunk budget must be positive")
    chunks: list[Chunk] = []
    start = 1

    def close(end: int) -> None:
        text = "\n".join(lines[start - 1 : end])
        locator = Locator(start, end, digest_bytes(text.encode("utf-8")))
        chunks.append(Chunk(Support(source.source_id, locator), text))

    def tokens(text: str) -> int:
        value = count_tokens(text)
        if type(value) is not int or value < 0:
            raise OcError(R.RUNTIME_RESPONSE_INVALID, "the tokenizer returned an invalid count")
        return value

    for number, line in enumerate(lines, 1):
        if tokens(line) > max_tokens:
            raise OcError(R.RUNTIME_LINE_TOO_LONG, "a line exceeds the limit", where=f"{number}")
        # Count the joined text: tokens can merge or split across a line break.
        if number > start and tokens("\n".join(lines[start - 1 : number])) > max_tokens:
            close(number - 1)
            start = number
    if lines:
        close(len(lines))
    return tuple(chunks)
