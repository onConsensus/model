"""The one place where retrieval asks whether something may be used."""

from __future__ import annotations

from dataclasses import dataclass

from oc.core.contracts import Locator, SourceRef
from oc.core.errors import Reason
from oc.core.interfaces import Action, RightsEvaluator, RightsResult


@dataclass(frozen=True, slots=True)
class Verdict:
    """`refusal` is None only when the use is allowed."""

    refusal: Reason | None
    decision_digest: str


@dataclass(frozen=True, slots=True)
class Gate:
    rights: RightsEvaluator
    policy_revision: str
    audience: str
    as_of: str

    def check(self, source: SourceRef, span: Locator | None, action: Action) -> Verdict:
        decision = self.rights.evaluate(
            source, span, action, self.audience, self.as_of, self.policy_revision
        )
        if decision.policy_revision != self.policy_revision:
            refusal: Reason | None = Reason.POLICY_REVISION_MISMATCH
        elif decision.expires is not None and decision.expires <= self.as_of:
            refusal = Reason.RIGHTS_UNKNOWN
        elif decision.result is RightsResult.ALLOW:
            refusal = None
        elif decision.result is RightsResult.DENY:
            refusal = Reason.RIGHTS_DENIED
        else:
            refusal = Reason.RIGHTS_UNKNOWN
        return Verdict(refusal, decision.decision_digest)
