"""Limits that apply before any live request. This package never makes one.

The numbers are our own conservative limits, not a statement of a provider's
terms. `terms_reviewed` stays null until a person has read those terms, and
until then every request is refused.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from oc.bibliography.reasons import BibliographyReason as R
from oc.core.canonical import load_file
from oc.core.errors import OcError
from oc.core.schema import validate


@cache
def providers() -> Mapping[str, Mapping[str, Any]]:
    document = load_file(Path(__file__).with_name("providers.json"))
    validate(document, "v1/bibliography/providers.schema.json")
    return {item["provider"]: item for item in document["providers"]}


@dataclass(slots=True)
class Gate:
    """What a future client must ask before each request. Times are its own milliseconds."""

    provider: str
    terms: Mapping[str, Any] = field(default_factory=dict)
    sent: int = 0
    ready_at: int = 0

    def __post_init__(self) -> None:
        self.terms = self.terms or providers()[self.provider]

    def request(self, now_ms: int) -> None:
        """Count one request, or refuse it."""
        if self.terms["terms_reviewed"] is None or self.terms["host"] is None:
            raise OcError(R.BIBLIOGRAPHY_TERMS_NOT_REVIEWED, "no person has reviewed these terms")
        if self.sent >= self.terms["max_requests_per_run"]:
            raise OcError(R.BIBLIOGRAPHY_REQUEST_LIMIT, "the request budget is spent")
        if now_ms < self.ready_at:
            raise OcError(R.BIBLIOGRAPHY_REQUEST_LIMIT, "too soon after the last request")
        self.sent += 1
        self.ready_at = now_ms + self.terms["min_interval_ms"]

    def failed(self, now_ms: int, attempt: int, retry_after_ms: int = 0) -> int:
        """When to try again after failure number `attempt`, counted from 1.

        A provider's own Retry-After can lengthen the wait and never shortens it.
        """
        waits = self.terms["retry_ms"]
        if attempt > len(waits):
            raise OcError(R.BIBLIOGRAPHY_REQUEST_LIMIT, "no retries are left")
        self.ready_at = max(self.ready_at, now_ms + max(waits[attempt - 1], retry_after_ms))
        return self.ready_at
