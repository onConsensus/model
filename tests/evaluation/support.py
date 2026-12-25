"""Responders that change one thing about an otherwise perfect submission."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

from oc.core.canonical import digest_object
from oc.evaluation.harness import Gateway, Response, run
from oc.evaluation.mock import responder
from oc.evaluation.report import score_submission
from oc.evaluation.suite import KeyStore, Suite

Edit = Callable[[dict[str, Any], dict[str, Any] | None], object]


def rebind(receipt: dict[str, Any], answers: dict[str, Any] | None) -> None:
    """Make an edited receipt internally consistent again."""
    if answers is not None:
        receipt["artifacts"][0]["digest"] = digest_object("evaluation_answers", answers)
    body = {key: value for key, value in receipt.items() if key != "receipt_digest"}
    receipt["receipt_digest"] = digest_object("receipt", body)


class Edited:
    """The reference puppet with an extra action or an edited answer on one case."""

    route = "reference"
    basis = "SIMULATED"

    def __init__(
        self,
        suite: Suite,
        keys: KeyStore,
        case_id: str,
        edit: Edit = lambda receipt, answers: None,
        act: Callable[[Gateway], object] = lambda gateway: None,
    ) -> None:
        self._inner = responder("reference", suite, keys)
        self._case_id, self._edit, self._act = case_id, edit, act

    def configuration(self) -> dict[str, Any]:
        return {"system": "edited"}

    def respond(self, view: dict[str, Any], gateway: Gateway) -> Response:
        response = self._inner.respond(view, gateway)
        if view["case_id"] != self._case_id:
            return response
        self._act(gateway)
        receipt = copy.deepcopy(dict(response.receipt))
        answers = copy.deepcopy(dict(response.answers)) if response.answers else None
        self._edit(receipt, answers)
        return Response(receipt, answers, response.duration_ms)


def report_for(suite: Suite, keys: KeyStore, system: Any) -> dict[str, Any]:
    return score_submission(suite, keys, run(suite, system))


def result_for(report: dict[str, Any], case_id: str) -> dict[str, Any]:
    found: dict[str, Any] = next(r for r in report["results"] if r["case_id"] == case_id)
    return found
