"""Public synthetic mathematical cases with separately specified answers."""

from __future__ import annotations

from typing import Any

from formal import cases
from oc.core.canonical import pretty
from oc.formal.checker_scope import bounds_digest
from oc.formal.dossier import statement_digest

CTX: dict[str, Any] = {
    "domains": [
        {"domain": "people", "sort": "ATOM", "members": ["a", "b", "c"]},
        {"domain": "small-integers", "sort": "INT", "members": ["-3", "-1", "0", "2"]},
        {"domain": "first-quorums", "sort": "SET", "members": [["a", "b"], ["a", "c"], ["b", "c"]]},
        {
            "domain": "second-quorums",
            "sort": "SET",
            "members": [["a", "b"], ["a", "d"], ["b", "d"]],
        },
    ],
    "graphs": [
        {
            "graph": "members",
            "nodes": ["a", "b", "c"],
            "edges": [["a", "b"], ["b", "c"], ["c", "a"]],
        }
    ],
}


def expr(op: str, *args: dict[str, Any], **fields: Any) -> dict[str, Any]:
    payload = {"args": list(args)} if args else {}
    return {"op": op} | payload | fields


def num(value: int) -> dict[str, Any]:
    return expr("integer", value=str(value))


def ratio(value: str) -> dict[str, Any]:
    return expr("rational", value=value)


def q(op: str, name: str, domain: str, body: dict[str, Any]) -> dict[str, Any]:
    return expr(op, bind=name, domain=domain, body=body)


def var(name: str) -> dict[str, Any]:
    return expr("variable", name=name)


def mathematical(expression: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "case_id": "invented-math",
        "synthetic": True,
        "context": CTX,
        "expression": expression,
        "assumptions": [],
        "max_operations": 10000,
    } | changes


def exact_fraction() -> dict[str, Any]:
    return mathematical(expr("mul", expr("add", ratio("1/6"), ratio("1/3")), ratio("3")))


def quorum_counterexample() -> dict[str, Any]:
    overlap = expr("intersect", var("q"), var("r"))
    predicate = expr("lt", num(0), expr("size", overlap))
    return mathematical(
        q("forall", "q", "first-quorums", q("forall", "r", "second-quorums", predicate))
    )


def ordered_quantifiers(swapped: bool) -> dict[str, Any]:
    edge = expr("edge", var("x"), var("y"), graph="members")
    if swapped:
        return mathematical(q("exists", "y", "people", q("forall", "x", "people", edge)))
    return mathematical(q("forall", "x", "people", q("exists", "y", "people", edge)))


def transition(what: str, **changes: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "case_id": "invented-transition",
        "synthetic": True,
        "states": ["idle", "wait", "ready", "retry"],
        "initial": ["idle"],
        "holds_at": ["ready"],
        "property": what,
        "edges": [["idle", "wait"], ["wait", "ready"], ["wait", "retry"], ["retry", "wait"]],
    } | changes


def typed_dossier(invalid: bool = False) -> dict[str, Any]:
    a = expr("lt", num(1), num(2))
    b = expr("eq", expr("add", num(1), num(2)), num(3))
    given = cases.assumption("given") | {"expression": a}
    implication = cases.assumption("implication") | {"expression": expr("implies", a, b)}
    output = cases.statement(
        "result",
        "CHECKED_INSTANCE",
        given=["given", "implication"],
        expression=expr("not", b) if invalid else b,
    )
    return cases.dossier(
        [given, implication, output],
        math_context=CTX,
        steps=[
            cases.step("result", "given", "implication", inference="MODUS_PONENS", citations=[])
        ],
    )


def capture(kind: str) -> tuple[dict[str, Any], dict[str, Any], bytes]:
    claim = cases.statement("candidate", "CHECKED_INSTANCE", over=[("FORALL", "x", "three")])
    target = cases.dossier([claim])
    artifact_file = b"Invented formal artifact for scope tests only. No checker ran.\n"
    artifact = cases.source(artifact_file, "artifact.txt") | {"source_id": "src.wave-artifact"}
    data = cases.lean_capture() | {"artifact": artifact}
    data["scope"] = {
        "statement_digest": statement_digest(target, "candidate"),
        "bounds_digest": bounds_digest(data["bounds"]),
        "artifact_digest": artifact["digest"],
        "covers": ["three"],
        "mode": "PROOF" if kind == "lean-report" else "EXHAUSTIVE",
    }
    if kind == "tlc-report":
        data |= {
            "checker_version": "invented-TLC",
            "outcome": "VIOLATED",
            "exhaustive": False,
            "witness": {
                "size": 3,
                "smallest": None,
                "items": ["Invented lasso"],
                "states": ["idle", "wait", "retry"],
                "loop_from": 1,
            },
        }
    return target, data, artifact_file


def independent_vote() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "case_id": "invented-heterogeneous-vote",
        "synthetic": True,
        "chances": ["1/2", "1/3", "1"],
        "threshold": 2,
    }


EXERCISES = [
    {
        "case_id": "independent-vote",
        "command": ["vote-model", "vote.json"],
        "field": "probability",
        "expected": "2/3",
    },
    {
        "case_id": "fraction",
        "command": ["evaluate", "rational.json"],
        "field": "value",
        "expected": "3/2",
    },
    {
        "case_id": "remainder",
        "command": ["evaluate", "remainder.json"],
        "field": "value",
        "expected": "2",
    },
    {
        "case_id": "alternating-quantifiers",
        "command": ["evaluate", "alternating.json"],
        "field": "value",
        "expected": True,
    },
    {
        "case_id": "swapped-quantifiers",
        "command": ["evaluate", "swapped.json"],
        "field": "value",
        "expected": False,
    },
    {
        "case_id": "disjoint-quorums",
        "command": ["evaluate", "quorums.json"],
        "field": "value",
        "expected": False,
    },
    {
        "case_id": "reachability",
        "command": ["temporal", "reachable.json"],
        "field": "positive_path",
        "expected": ["idle", "wait", "ready"],
    },
    {
        "case_id": "liveness-cycle",
        "command": ["temporal", "inevitable.json"],
        "field": "status",
        "expected": "VIOLATED_IN_MODEL",
    },
]


def committed() -> dict[str, bytes]:
    documents = {
        "rational.json": exact_fraction(),
        "remainder.json": mathematical(expr("mod", num(-7), num(3))),
        "alternating.json": ordered_quantifiers(False),
        "swapped.json": ordered_quantifiers(True),
        "quorums.json": quorum_counterexample(),
        "reachable.json": transition("REACHABLE"),
        "inevitable.json": transition("INEVITABLY"),
        "vote.json": independent_vote(),
        "typed-dossier.json": typed_dossier(),
        "invalid-inference.json": typed_dossier(True),
        "exercises.json": {"schema_version": "1.0", "synthetic": True, "cases": EXERCISES},
    }
    files = {f"math/{name}": pretty(doc).encode() for name, doc in documents.items()}
    for checker in ("lean-report", "tlc-report"):
        _, report, artifact = capture(checker)
        data = pretty(report).encode()
        files[f"math/{checker}/artifact.txt"] = artifact
        files[f"math/{checker}/capture.json"] = data
        files[f"math/{checker}/source.json"] = pretty(cases.source(data, "capture.json")).encode()
    return files
