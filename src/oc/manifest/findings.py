"""A list of check outcomes and the verdict they allow.

A finding is one check that passed, failed or could not be decided. The verdict
is the weakest required outcome, so an unknown never becomes a pass.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from oc.core.contracts import Outcome
from oc.core.errors import OcError


@dataclass(frozen=True, slots=True)
class Finding:
    check: str
    outcome: Outcome
    code: str | None = None
    subject: str = ""
    required: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "outcome": self.outcome.value,
            "code": self.code,
            "subject": self.subject,
            "required": self.required,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Finding:
        return cls(
            data["check"],
            Outcome(data["outcome"]),
            data["code"],
            data["subject"],
            data["required"],
        )


@dataclass(slots=True)
class Findings:
    items: list[Finding] = field(default_factory=list)

    def _add(self, finding: Finding) -> None:
        if finding not in self.items:
            self.items.append(finding)

    def ok(self, check: str, subject: str = "") -> None:
        self._add(Finding(check, Outcome.PASS, None, subject))

    def fail(self, check: str, code: StrEnum, subject: str = "", *, required: bool = True) -> None:
        self._add(Finding(check, Outcome.FAIL, code.value, subject, required))

    def unknown(
        self, check: str, code: StrEnum, subject: str = "", *, required: bool = True
    ) -> None:
        self._add(Finding(check, Outcome.UNKNOWN, code.value, subject, required))

    def refused(self, check: str, error: OcError, subject: str = "") -> None:
        self._add(Finding(check, Outcome.FAIL, error.code.value, subject or error.where))

    def extend(self, items: Iterable[Finding]) -> None:
        for item in items:
            self._add(item)

    def settle(self, check: str, subject: str = "") -> None:
        """Record a pass for `check` unless something already spoke against it."""
        if not any(item.check == check for item in self.items):
            self.ok(check, subject)

    @property
    def verdict(self) -> Outcome:
        required = [item.outcome for item in self.items if item.required]
        if Outcome.FAIL in required:
            return Outcome.FAIL
        if Outcome.UNKNOWN in required or not required:
            return Outcome.UNKNOWN
        return Outcome.PASS

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(sorted({item.code for item in self.items if item.code}))

    def to_list(self) -> list[dict[str, Any]]:
        """Problems one by one, in a stable order. Passes are listed as well."""
        return [
            item.to_dict()
            for item in sorted(self.items, key=lambda i: (i.check, i.subject, i.code or ""))
        ]
