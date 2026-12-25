"""Use the statistics area's assessments (#15) for statistical statements.

Only the published `v1/statistics/assessment` document is read, so neither area
imports the other. Anything unexpected in it is unknown, never support.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import Outcome
from oc.factcheck.facts import Fact


def _intact(document: Any) -> bool:
    if not isinstance(document, dict) or document.get("schema_version") != "1.0":
        return False
    body = {k: v for k, v in document.items() if k != "assessment_digest"}
    return document.get("assessment_digest") == digest_object("statistics.assessment", body)


class Assessments:
    def __init__(self, documents: Iterable[Any]) -> None:
        self._known = {str(d["assessment_digest"]): d for d in documents if _intact(d)}

    def supports(self, fact: Fact, statement: str) -> Outcome:
        """An undecided result does not carry a statement of significance either."""
        found = self._known.get(fact.assessment or "", {})
        if found.get("verdict") != "PASS":
            return Outcome.UNKNOWN
        answers = {
            "SUPPORTED": Outcome.PASS,
            "REFUTED": Outcome.FAIL,
            "INCONCLUSIVE": Outcome.FAIL,
        }
        return answers.get(str(found.get("outcome")), Outcome.UNKNOWN)
