"""Path patterns: `*` stays inside one segment, `**` crosses segments."""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import cache


@cache
def _compile(pattern: str) -> re.Pattern[str]:
    parts: list[str] = []
    segments = pattern.split("/")
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        if segment == "**":
            parts.append(".+" if last else "(?:[^/]+/)*")
        else:
            text = "[^/]*".join(re.escape(piece) for piece in segment.split("*"))
            parts.append(text if last else text + "/")
    return re.compile("".join(parts), re.DOTALL)


def matches(path: str, patterns: Iterable[str]) -> bool:
    return any(_compile(pattern).fullmatch(path) for pattern in patterns)
