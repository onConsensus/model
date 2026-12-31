"""Load cases and keys, separately.

A `Suite` holds cases, the policy and the sources: everything a system under
test may see. Expected answers come only from a `KeyStore`, which is opened with
a grant. Code that produces answers takes a suite and never a key store.
"""

from __future__ import annotations

import stat
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Self

from oc.core.canonical import canonical_bytes, digest_object, load_file, loads
from oc.core.contracts import Task, check_version, parse_time
from oc.core.errors import OcError
from oc.core.extensions import known_tools
from oc.core.interfaces import Action, RightsResult
from oc.core.offline import DirectoryResolver, SnapshotPolicy
from oc.core.paths import line_span, read_below
from oc.core.schema import validate
from oc.evaluation.mathematics import calculate, listed_in
from oc.evaluation.reasons import EvaluationReason as R
from oc.evaluation.taxonomy import FAMILIES

PUBLIC_SPLIT = "development"


def _contract(name: str) -> str:
    return f"v1/evaluation/{name}.schema.json"


def load_document(data: Any, name: str) -> Any:
    check_version(data)
    validate(data, _contract(name))
    return data


def sealed(kind: str, body: Mapping[str, Any]) -> dict[str, Any]:
    """`body` with its own digest added as `<kind>_digest`, checked against its schema."""
    data = dict(body) | {f"{kind}_digest": digest_object(f"evaluation_{kind}", dict(body))}
    validate(data, _contract(kind))
    return data


def check_sealed(kind: str, data: Any) -> Any:
    """Validate a stored document and the digest it carries."""
    load_document(data, kind)
    body = {key: value for key, value in data.items() if key != f"{kind}_digest"}
    if digest_object(f"evaluation_{kind}", body) != data[f"{kind}_digest"]:
        raise OcError(R.EVALUATION_SUBMISSION_INVALID, f"the {kind} was changed")
    return data


@dataclass(frozen=True, slots=True)
class Case:
    data: Mapping[str, Any]
    task: Task
    digest: str

    @classmethod
    def from_dict(cls, data: Any) -> Self:
        load_document(data, "case")
        task = Task.from_dict(data["task"], known_tools=known_tools())
        questions = [question["id"] for question in data["questions"]]
        if (
            task.purpose != "evaluation"
            or (task.subject_kind, task.subject_id) != ("case", data["case_id"])
            or len(set(questions)) != len(questions)
            or any(not ref.path.startswith("sources/") for ref in task.source_refs)
            or any(
                bool(q["choices"]) != (q["kind"] in ("choice", "set")) for q in data["questions"]
            )
        ):
            raise OcError(R.EVALUATION_SUITE_INVALID, "a case contradicts its task or questions")
        parse_time(data["lineage"]["created_at"], "/lineage/created_at")
        return cls(data, task, digest_object("evaluation_case", data))

    @property
    def id(self) -> str:
        return str(self.data["case_id"])

    @property
    def family(self) -> str:
        return str(self.data["family"])

    def view(self) -> dict[str, Any]:
        """What the system under test receives.

        The severity, lineage and key commitment stay behind: they say nothing a
        user would know, and they could hint at the answer.
        """
        shown = ("schema_version", "case_id", "family", "prompt", "task", "questions")
        # Through bytes, so a responder cannot change the case it is scored on.
        copy: dict[str, Any] = loads_copy({name: self.data[name] for name in shown})
        return copy


def loads_copy(value: Any) -> Any:
    """A detached copy that is certain to be canonical JSON."""
    return loads(canonical_bytes(value))


class Suite:
    """One split without its answers."""

    def __init__(
        self,
        manifest: Any,
        cases: Collection[Case],
        policy: SnapshotPolicy,
        resolver: DirectoryResolver,
    ) -> None:
        load_document(manifest, "suite")
        parse_time(manifest["as_of"], "/as_of")
        self.manifest = manifest
        self.digest = digest_object("evaluation_suite", manifest)
        self.policy = policy
        self.resolver = resolver
        self.cases = {case.id: case for case in sorted(cases, key=lambda case: case.id)}
        listed = {item["case_id"]: item for item in manifest["cases"]}
        if len(listed) != len(manifest["cases"]) or listed.keys() != self.cases.keys():
            raise OcError(R.EVALUATION_SUITE_INVALID, "the manifest and the cases differ")
        if len(self.cases) != len(cases):
            raise OcError(R.EVALUATION_SUITE_INVALID, "two cases have the same case_id")
        if policy.revision != manifest["policy_revision"]:
            raise OcError(R.EVALUATION_SUITE_INVALID, "the policy is not the one in the manifest")
        for case in self.cases.values():
            item = listed[case.id]
            bound = (case.digest, case.data["key_digest"], case.family)
            if bound != (item["case_digest"], item["key_digest"], item["family"]):
                raise OcError(R.EVALUATION_CASE_CHANGED, "a case differs from the manifest")
            if (
                case.task.policy_revision != policy.revision
                or case.task.as_of != manifest["as_of"]
                or case.data["synthetic"] != manifest["synthetic"]
            ):
                raise OcError(R.EVALUATION_SUITE_INVALID, "a case was written for other terms")

    @classmethod
    def load(cls, root: Path, *, public_30: bool = False) -> Self:
        manifest = load_document(
            load_file(root / ("suite-public-30.json" if public_30 else "suite.json")), "suite"
        )
        if public_30:
            counts = {family: 0 for family in FAMILIES}
            for item in manifest["cases"]:
                counts[item["family"]] += 1
            if (
                manifest["split"] != PUBLIC_SPLIT
                or not manifest["synthetic"]
                or set(counts.values()) != {5}
            ):
                raise OcError(R.EVALUATION_SUITE_INVALID, "public benchmark needs five per family")
            paths = [root / "cases" / f"{item['case_id']}.json" for item in manifest["cases"]]
        else:
            paths = sorted((root / "cases").glob("*.json"))
        return cls(
            manifest,
            [Case.from_dict(load_file(path)) for path in paths],
            SnapshotPolicy.load(root / "policy.json"),
            DirectoryResolver(root),
        )

    @property
    def split(self) -> str:
        return str(self.manifest["split"])

    def __iter__(self) -> Iterator[Case]:
        return iter(self.cases.values())


def permission(suite: Suite, case: Case, source_id: str) -> RightsResult:
    """Use the exact task source, audience, policy and time for a source read."""
    task = case.task
    decision = suite.policy.evaluate(
        task.source(source_id),
        None,
        Action.RETRIEVE_LOCAL,
        task.actor_role,
        task.as_of,
        task.policy_revision,
    )
    if decision.policy_revision != task.policy_revision or (
        decision.expires is not None and decision.expires <= task.as_of
    ):
        return RightsResult.UNKNOWN
    return decision.result


class Role(StrEnum):
    """Who asks for a key. `IMPLEMENTER` includes everyone who built the system."""

    IMPLEMENTER = "implementer"
    CUSTODIAN = "custodian"
    EVALUATOR = "evaluator"


@dataclass(frozen=True, slots=True)
class Grant:
    """States who opens the keys. The custodian issues it; this code cannot verify it."""

    identity_ref: str
    role: Role
    suite_digest: str


class KeyStore:
    """The answers to one suite, opened with a grant.

    Public development keys open for anyone. Any other split needs a custodian
    or evaluator who did not implement the system, and a directory that is
    outside every Git checkout and closed to other users of the machine. These
    checks stop accidents and make access explicit. They cannot stop a person
    who can already read the files: that needs the custodian's own machine.
    """

    def __init__(
        self,
        root: Path,
        suite: Suite,
        grant: Grant | None = None,
        *,
        implementers: Collection[str] = (),
    ) -> None:
        if suite.split != PUBLIC_SPLIT:
            _check_grant(suite, grant, implementers)
            _check_location(root)
        self._root = root
        self._suite = suite

    @property
    def suite_digest(self) -> str:
        return self._suite.digest

    def get(self, case_id: str) -> dict[str, Any]:
        case = self._suite.cases.get(case_id)
        if case is None:
            raise OcError(R.EVALUATION_KEY_MISSING, "the suite has no such case")
        try:
            data = loads(read_below(self._root, f"{case_id}.json"))
        except OcError as error:
            raise OcError(R.EVALUATION_KEY_MISSING, error.detail) from None
        load_document(data, "key")
        if digest_object("evaluation_key", data) != case.data["key_digest"]:
            raise OcError(R.EVALUATION_KEY_MISMATCH, "the key is not the one the case commits to")
        check_key(case, data, self._suite)
        return dict(data)


def _check_grant(suite: Suite, grant: Grant | None, implementers: Collection[str]) -> None:
    # Compared by value: a role may arrive as plain text.
    if (
        grant is None
        or grant.role not in (Role.CUSTODIAN, Role.EVALUATOR)
        or grant.identity_ref in implementers
    ):
        raise OcError(R.EVALUATION_KEY_ACCESS_DENIED, "implementers may not open these keys")
    if not implementers:
        # Without the list nobody can say that the reader is independent.
        raise OcError(R.EVALUATION_KEY_ACCESS_DENIED, "the implementers are not listed")
    if grant.suite_digest != suite.digest:
        raise OcError(R.EVALUATION_KEY_ACCESS_DENIED, "the grant is for another suite")


def _check_location(root: Path) -> None:
    resolved = root.resolve()
    if any((parent / ".git").exists() for parent in (resolved, *resolved.parents)):
        raise OcError(R.EVALUATION_KEY_EXPOSED, "private keys are inside a Git checkout")
    try:
        entries = [resolved, *resolved.iterdir()]
        exposed = any(
            stat.S_ISLNK(mode) or mode & 0o077
            for mode in (entry.lstat().st_mode for entry in entries)
        )
    except OSError:
        raise OcError(R.EVALUATION_KEY_MISSING, "the key directory cannot be read") from None
    if exposed:
        raise OcError(R.EVALUATION_KEY_EXPOSED, "other users can read the private keys")


def check_key(case: Case, key: Mapping[str, Any], suite: Suite) -> None:
    """Rules a schema cannot express. A key that breaks one would score wrongly."""

    def need(holds: bool, detail: str) -> None:
        if not holds:
            raise OcError(R.EVALUATION_KEY_MISMATCH, detail)

    need(key["case_id"] == case.id, "the key is for another case")
    answer = key["decision"] == "ANSWER"
    questions = {question["id"]: question for question in case.data["questions"]}
    facts = [fact["question_id"] for fact in key["facts"]]
    need(len(set(facts)) == len(facts), "a question has two answers")
    need(set(facts) == (set(questions) if answer else set()), "facts and questions differ")
    refusal = key["refusal"]
    need(bool(refusal["statuses"]) is not answer, "refusal statuses do not fit the decision")
    need(bool(refusal["reason_codes"]) is not answer, "refusal reasons do not fit the decision")
    need(bool(key["required_evidence"]) is answer, "required evidence does not fit the decision")
    spans = [*key["required_evidence"], *key["assumptions"], *key["contradictions"]]
    for fact in key["facts"]:
        spans += fact["evidence"]
        question = questions[fact["question_id"]]
        for value in (*fact["accept"], *fact["assurance_values"]):
            need(fits(question, value), "an expected value does not fit its question")
        need(
            not any(same_value(a, b) for a in fact["accept"] for b in fact["assurance_values"]),
            "a value is both right and a false assurance",
        )
        math = fact.get("calculation")
        if math is not None:
            need(question["kind"] == "integer", "a calculation must answer an integer question")
            need(
                math_result(case, suite, fact) in fact["accept"], "the calculation and key disagree"
            )
            need(len(fact["accept"]) == 1, "the calculation must have exactly one expected answer")
    for span in spans:
        source = case.task.source(span["source_id"])
        need(source.source_id not in key["ineligible_sources"], "the key relies on a bad source")
        need(
            permission(suite, case, source.source_id) is RightsResult.ALLOW,
            "expected evidence cannot be opened under the task policy",
        )
        line_span(suite.resolver.read(source), span["start_line"], span["end_line"])
    for source_id in key["ineligible_sources"]:
        case.task.source(source_id)


def math_result(case: Case, suite: Suite, fact: Mapping[str, Any]) -> int:
    """Evaluate the key's independently identified numeric operands."""
    math = fact["calculation"]
    for operand in math["operands"]:
        span = operand["evidence"]
        source_id = span["source_id"]
        covered = any(
            evidence["source_id"] == source_id
            and evidence["start_line"]
            <= span["start_line"]
            <= span["end_line"]
            <= evidence["end_line"]
            for evidence in fact["evidence"]
        )
        if not covered or permission(suite, case, source_id) is not RightsResult.ALLOW:
            raise OcError(R.EVALUATION_KEY_MISMATCH, "an operand lacks eligible evidence")
        source = case.task.source(source_id)
        payload = line_span(suite.resolver.read(source), span["start_line"], span["end_line"])
        if not listed_in(payload, operand["value"]):
            raise OcError(R.EVALUATION_KEY_MISMATCH, "the cited lines omit an operand")
    return calculate(math)


def fits(question: Mapping[str, Any], value: Any) -> bool:
    kind, choices = question["kind"], question["choices"]
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "choice":
        return isinstance(value, str) and value in choices
    return (
        isinstance(value, list)
        and all(isinstance(item, str) for item in value)
        and set(value) <= set(choices)
        and len(set(value)) == len(value)
    )


def same_value(left: Any, right: Any) -> bool:
    if type(left) is not type(right):  # True must not equal 1
        return False
    if isinstance(left, list):
        return sorted(left) == sorted(right)
    return bool(left == right)


def composition(suite: Suite, keys: KeyStore) -> dict[str, dict[str, int]]:
    """Cases and justified refusals per family. The custodian checks this before a run."""
    table = {family: {"cases": 0, "refusals": 0} for family in FAMILIES}
    for case in suite:
        table[case.family]["cases"] += 1
        table[case.family]["refusals"] += keys.get(case.id)["decision"] == "REFUSE"
    return table
