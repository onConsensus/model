"""What was derived from a withdrawn source."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping


def descendants(parents: Mapping[str, Collection[str]], roots: Iterable[str]) -> frozenset[str]:
    """Everything derived, at any distance, from `roots`. The roots are not included.

    `parents` maps an artifact to what it was made from. An artifact with
    several parents is included when any one of them is.
    """
    children: dict[str, list[str]] = {}
    for child, sources in parents.items():
        for source in sources:
            children.setdefault(source, []).append(child)
    start = set(roots)
    found: set[str] = set()
    queue = list(start)
    while queue:
        for child in children.get(queue.pop(), ()):
            if child not in found and child not in start:
                found.add(child)
                queue.append(child)
    return frozenset(found)
