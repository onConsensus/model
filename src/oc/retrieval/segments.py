"""Conservative Markdown boundaries for exact-line scientific retrieval."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence

from oc.core.canonical import digest_bytes
from oc.core.contracts import Locator
from oc.core.errors import OcError
from oc.retrieval.reasons import RetrievalReason as R

_MAX_BLOCK_LINES = 128
_MAX_SPAN_BYTES = 64 * 1024
_PARAGRAPH_LINES = 12
_HEADING = re.compile(rb"^ {0,3}#{1,6}(?:[ \t]|$)")
_FENCE = re.compile(rb"^ {0,3}(`{3,}|~{3,})")
_TABLE_RULE = re.compile(rb"^[|:\- \t]+$")


def _block_end(lines: Sequence[bytes], start: int, closing: re.Pattern[bytes]) -> int:
    for position in range(start + 1, min(len(lines), start + _MAX_BLOCK_LINES)):
        if closing.fullmatch(lines[position].strip()):
            return position + 1
    raise OcError(R.RETRIEVAL_SEGMENTATION_INCOMPLETE, "an exact block has no bounded closing line")


def _table_start(lines: Sequence[bytes], start: int) -> bool:
    if start + 1 >= len(lines) or b"|" not in lines[start]:
        return False
    rule = lines[start + 1].strip()
    return b"|" in rule and b"-" in rule and bool(_TABLE_RULE.fullmatch(rule))


def _structural(line: bytes) -> bool:
    return bool(_HEADING.match(line) or _FENCE.match(line)) or line.strip().startswith(
        (b"$$", b"\\[")
    )


def _end(lines: Sequence[bytes], start: int) -> int:
    line = lines[start]
    trimmed = line.strip()
    if not trimmed:
        end = start + 1
        while end < len(lines) and end - start < _PARAGRAPH_LINES and not lines[end].strip():
            end += 1
        return end
    if start == 0 and trimmed == b"---":
        return _block_end(lines, start, re.compile(rb"(?:---|\.\.\.)"))
    if fence := _FENCE.match(line):
        marker = fence[1]
        closing = re.compile(re.escape(marker[:1]) + rb"{" + str(len(marker)).encode() + rb",}")
        return _block_end(lines, start, closing)
    for opening, closing_marker in ((b"$$", b"$$"), (b"\\[", b"\\]")):
        if trimmed.startswith(opening):
            if trimmed[len(opening) :].endswith(closing_marker):
                return start + 1
            return _block_end(lines, start, re.compile(re.escape(closing_marker)))
    if _table_start(lines, start):
        end = start + 2
        while end < len(lines) and b"|" in lines[end] and not _structural(lines[end]):
            if end - start >= _MAX_BLOCK_LINES:
                raise OcError(R.RETRIEVAL_SEGMENTATION_INCOMPLETE, "a table exceeds the line limit")
            end += 1
        return end
    if _HEADING.match(line):
        return start + 1

    end = start + 1
    while (
        end < len(lines)
        and end - start < _PARAGRAPH_LINES
        and lines[end].strip()
        and not _structural(lines[end])
        and not _table_start(lines, end)
    ):
        end += 1
    return end


def scientific_segments(data: bytes) -> Iterator[tuple[Locator, str]]:
    """Preserve whole bounded tables, equations and code fences and exact source spans."""
    lines = data.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    start = 0
    while start < len(lines):
        end = _end(lines, start)
        raw = b"\n".join(lines[start:end])
        if len(raw) > _MAX_SPAN_BYTES:
            raise OcError(
                R.RETRIEVAL_SEGMENTATION_INCOMPLETE, "a source span exceeds the byte limit"
            )
        yield Locator(start + 1, end, digest_bytes(raw)), raw.decode("utf-8")
        start = end
