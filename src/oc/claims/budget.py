"""Structural limits for one deterministic claim query."""

from __future__ import annotations

from dataclasses import dataclass

from oc.claims.reasons import ClaimsReason as R
from oc.core.errors import OcError


@dataclass(frozen=True, slots=True)
class Limits:
    max_depth: int = 32
    max_claims: int = 256
    max_work: int = 20_000

    def __post_init__(self) -> None:
        for value, maximum in (
            (self.max_depth, 128),
            (self.max_claims, 1024),
            (self.max_work, 100_000),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise OcError(
                    R.CLAIMS_LIMIT_INVALID, "claim query limit is outside the permitted range"
                )


@dataclass(slots=True)
class Budget:
    limits: Limits
    work: int = 0

    def tick(self) -> None:
        self.charge(1)

    def charge(self, amount: int) -> None:
        if self.work + amount > self.limits.max_work:
            self.stop()
        self.work += amount

    def depth(self, depth: int) -> None:
        if depth > self.limits.max_depth:
            self.stop()

    def claims(self, count: int) -> None:
        if count > self.limits.max_claims:
            self.stop()

    @staticmethod
    def stop() -> None:
        raise OcError(R.CLAIMS_TRAVERSAL_LIMIT, "claim query exhausted its structural budget")
