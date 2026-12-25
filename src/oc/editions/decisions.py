"""Recorded decisions from a file, for use until a review registry is connected."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from oc.core.canonical import load_file
from oc.core.interfaces import HumanDecision
from oc.core.schema import validate


class SnapshotRegistry:
    """A `ReviewRegistry` over a fixed list.

    It checks digest and time only. Whether a person was allowed to decide is
    for the review area (#6); until then the file has to be trusted.
    """

    def __init__(self, document: Any) -> None:
        validate(document, "v1/editions/decisions.schema.json")
        self._decisions = [HumanDecision(**item) for item in document["decisions"]]

    @classmethod
    def load(cls, path: Path) -> SnapshotRegistry:
        return cls(load_file(path))

    def decisions(self, subject_digest: str, as_of: str) -> Sequence[HumanDecision]:
        return [
            item
            for item in self._decisions
            if item.subject_digest == subject_digest
            and item.decided_at <= as_of
            and (item.expires is None or as_of < item.expires)
        ]
