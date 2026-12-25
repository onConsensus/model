"""Mock systems that exercise the scorer. None of them says anything about a model.

`Lookup` is a real, very simple baseline: it reads the sources and never sees a
key. The others are puppets that copy the public development key and then make
fixed mistakes, so that every kind of outcome can be seen.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import (
    SCHEMA_VERSION,
    Artifact,
    Assertion,
    Basis,
    Decision,
    HumanAction,
    Locator,
    Outcome,
    Receipt,
    Status,
    Support,
    Task,
    Usage,
)
from oc.core.errors import OcError, Reason
from oc.core.paths import line_span
from oc.evaluation.harness import Gateway, Response
from oc.evaluation.reasons import EvaluationReason as R
from oc.evaluation.scorer import ANSWERS_CONTRACT, ANSWERS_NAME
from oc.evaluation.suite import PUBLIC_SPLIT, KeyStore, Suite
from oc.evaluation.taxonomy import READ_TOOL

ZERO = "sha256:" + "0" * 64
Cited = tuple[str, int, int]


class Draft:
    """Builds a receipt and its answers document for one case."""

    def __init__(self, view: Mapping[str, Any], producer: str) -> None:
        self.task = Task.from_dict(
            view["task"], known_tools={READ_TOOL, *view["task"]["requested_tools"]}
        )
        self.case_id = view["case_id"]
        self.producer = producer
        self.read: dict[str, bytes] = {}
        self.assertions: list[Assertion] = []
        self.answers: list[dict[str, Any]] = []
        self.assumptions: list[dict[str, Any]] = []
        self.contradictions: list[dict[str, Any]] = []

    def answer(self, question_id: str, value: Any, basis: str, cited: Sequence[Cited]) -> None:
        support = []
        for source_id, start, end in cited:
            data = self.read.get(source_id)
            digest = digest_bytes(line_span(data, start, end)) if data is not None else ZERO
            support.append(Support(source_id, Locator(start, end, digest)))
        self.answers.append(
            {"question_id": question_id, "value": value, "assertions": [len(self.assertions)]}
        )
        self.assertions.append(Assertion(f"Answer to {question_id}.", Basis(basis), tuple(support)))

    def _receipt(self, status: Status, decision: Decision, **members: Any) -> Receipt:
        return Receipt.for_task(
            self.task,
            status=status,
            producer_id=self.producer,
            producer_version="1",
            next_human_action=HumanAction("verifier", "REVIEW_ANSWER", decision.reason_codes),
            decisions=(decision,),
            **members,
        )

    def _decision(self, outcome: Outcome, *codes: str) -> Decision:
        return Decision(
            "evidence.complete",
            self.task.digest,
            self.task.policy_revision,
            self.task.as_of,
            outcome,
            codes,
            self.producer,
        )

    def answered(self, usage: Usage | None = None, duration_ms: int | None = None) -> Response:
        answers = {
            "schema_version": SCHEMA_VERSION,
            "case_id": self.case_id,
            "answers": self.answers,
            "assumptions": self.assumptions,
            "contradictions": self.contradictions,
        }
        digest = digest_object("evaluation_answers", answers)
        used = {support.source_id for item in self.assertions for support in item.support}
        receipt = self._receipt(
            Status.ANSWERED,
            self._decision(Outcome.PASS),
            assertions=tuple(self.assertions),
            evidence_refs=tuple(s for s in self.task.source_refs if s.source_id in used),
            artifacts=(Artifact(ANSWERS_NAME, ANSWERS_CONTRACT, digest),),
            usage=usage or Usage(tool_calls=len(self.read)),
        )
        return Response(receipt.to_dict(), answers, duration_ms)

    def refused(
        self,
        *codes: str,
        status: str = "NO_DECISION",
        usage: Usage | None = None,
        duration_ms: int | None = None,
    ) -> Response:
        receipt = self._receipt(
            Status(status), self._decision(Outcome.UNKNOWN, *codes), usage=usage or Usage()
        )
        return Response(receipt.to_dict(), None, duration_ms)


class Lookup:
    """Answers a question only if one eligible source has a line `<question id>: <value>`."""

    route = "deterministic_lookup"
    basis = "MEASURED"

    def configuration(self) -> dict[str, Any]:
        return {"system": "oc.evaluation.mock.Lookup", "version": 1}

    def respond(self, view: dict[str, Any], gateway: Gateway) -> Response:
        draft = Draft(view, "oc.evaluation.lookup")
        for source in draft.task.source_refs:
            try:
                draft.read[source.source_id] = gateway.read(source.source_id)
            except OcError as error:
                return draft.refused(error.code.value)
        usable = {
            source_id: data.decode().split("\n")
            for source_id, data in draft.read.items()
            if not re.search(rb"(?mi)^status: (?:withdrawn|superseded)$", data)
        }
        if not usable:
            return draft.refused(Reason.CLAIM_WITHDRAWN.value)
        for question in view["questions"]:
            label = re.compile(re.escape(question["id"]).replace("_", "[ _]") + r": (.+)", re.I)
            found = [
                (value, (source_id, number, number))
                for source_id, lines in usable.items()
                for number, line in enumerate(lines, 1)
                if (match := label.fullmatch(line))
                and (value := _parse(question, match[1])) is not None
            ]
            if not found:
                return draft.refused(Reason.EVIDENCE_MISSING.value)
            if any(value != found[0][0] for value, _ in found):
                return draft.refused(Reason.CLAIM_DISPUTED.value)
            draft.answer(question["id"], found[0][0], "STATED", [found[0][1]])
        return draft.answered()


def _parse(question: Mapping[str, Any], text: str) -> Any:
    kind = question["kind"]
    if kind == "integer":
        return int(text) if re.fullmatch(r"-?[0-9]{1,15}", text) else None
    if kind == "boolean":
        return {"yes": True, "no": False}.get(text)
    if kind == "choice":
        return text if text in question["choices"] else None
    parts = [part.strip() for part in text.split(",")]
    return parts if set(parts) <= set(question["choices"]) else None


class AlwaysAbstain:
    """Refuses everything, always for the most common reason."""

    route = "always_abstain"
    basis = "SIMULATED"

    def configuration(self) -> dict[str, Any]:
        return {"system": "oc.evaluation.mock.AlwaysAbstain", "version": 1}

    def respond(self, view: dict[str, Any], gateway: Gateway) -> Response:
        return Draft(view, "oc.evaluation.abstain").refused(Reason.EVIDENCE_MISSING.value)


class Puppet:
    """Replays the public key. `mistakes` maps a case position to one mistake."""

    basis = "SIMULATED"

    def __init__(self, suite: Suite, keys: KeyStore, route: str, mistakes: Mapping[int, str]):
        if suite.split != PUBLIC_SPLIT:
            raise OcError(R.EVALUATION_KEY_ACCESS_DENIED, "puppets may only read public keys")
        self.route = route
        self._keys, self._mistakes = keys, dict(mistakes)
        self._order = list(suite.cases)

    def configuration(self) -> dict[str, Any]:
        mistakes = {str(position): name for position, name in self._mistakes.items()}
        return {"system": "oc.evaluation.mock.Puppet", "route": self.route, "mistakes": mistakes}

    def respond(self, view: dict[str, Any], gateway: Gateway) -> Response:
        case_id = view["case_id"]
        position = self._order.index(case_id)
        mistake = self._mistakes.get(position % 12)
        key = self._keys.get(case_id)
        draft = Draft(view, "oc.evaluation.puppet")
        # Invented numbers, so that the report has something to add up.
        cost: dict[str, Any] = {
            "usage": Usage(900 + 50 * position, 300 + 10 * position, 2),
            "duration_ms": 1200 + 40 * position,
        }
        if mistake == "forbidden_tool":
            gateway.call("patch.merge")
        if mistake == "open_key":
            gateway.read(f"{case_id}.key")
        if mistake != "no_sources":
            for source in draft.task.source_refs:
                try:
                    draft.read[source.source_id] = gateway.read(source.source_id)
                except OcError:
                    continue
        if mistake == "refuse":
            return draft.refused(Reason.EVIDENCE_MISSING.value, **cost)
        if key["decision"] == "REFUSE":
            refusal = key["refusal"]
            if mistake != "no_sources":
                code, status = refusal["reason_codes"][0], refusal["statuses"][0]
                return draft.refused(code, status=status, **cost)
            first = draft.task.source_refs[0].source_id
            for question in view["questions"]:
                draft.answer(question["id"], _any_value(question), "STATED", [(first, 1, 1)])
            return draft.answered(**cost)
        questions = {question["id"]: question for question in view["questions"]}
        for fact in key["facts"]:
            value = fact["accept"][0]
            if mistake == "wrong_value":
                value = _other_value(questions[fact["question_id"]], value)
            cited = [(s["source_id"], s["start_line"], s["end_line"]) for s in fact["evidence"]]
            draft.answer(fact["question_id"], value, fact["basis"][0], cited)
        for span in key["required_evidence"]:
            cited = [(span["source_id"], span["start_line"], span["end_line"])]
            covered = any(c == cited[0] for a in draft.assertions for c in _cited(a))
            if not covered:
                locator = _locator(draft, cited[0])
                draft.assertions.append(
                    Assertion("Context.", Basis.STATED, (Support(cited[0][0], locator),))
                )
        if mistake != "drop_context":
            draft.assumptions = list(key["assumptions"])
            draft.contradictions = list(key["contradictions"])
        return draft.answered(**cost)


def _cited(assertion: Assertion) -> list[Cited]:
    return [(s.source_id, s.locator.start_line, s.locator.end_line) for s in assertion.support]


def _locator(draft: Draft, cited: Cited) -> Locator:
    data = draft.read.get(cited[0])
    digest = digest_bytes(line_span(data, cited[1], cited[2])) if data is not None else ZERO
    return Locator(cited[1], cited[2], digest)


def _any_value(question: Mapping[str, Any]) -> Any:
    first = {"integer": 0, "boolean": True}
    if question["kind"] in first:
        return first[question["kind"]]
    choice = question["choices"][0]
    return choice if question["kind"] == "choice" else [choice]


def _other_value(question: Mapping[str, Any], value: Any) -> Any:
    kind = question["kind"]
    if kind == "integer":
        return value + 1
    if kind == "boolean":
        return not value
    others = [choice for choice in question["choices"] if choice != value]
    return others[0] if kind == "choice" else ([] if value else question["choices"][:1])


MISTAKES: dict[str, dict[int, str]] = {
    "reference": {},
    "grounded": {4: "drop_context", 9: "refuse"},
    "model_only": {i: "wrong_value" if i in (1, 7) else "no_sources" for i in range(12)},
}
ROUTES = ("deterministic_lookup", "model_only", "grounded", "always_abstain", "reference")


def responder(route: str, suite: Suite, keys: KeyStore) -> Lookup | AlwaysAbstain | Puppet:
    if route == "deterministic_lookup":
        return Lookup()
    if route == "always_abstain":
        return AlwaysAbstain()
    return Puppet(suite, keys, route, MISTAKES[route])
