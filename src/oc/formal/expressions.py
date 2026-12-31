"""Typed finite expressions. Normalization is syntactic, with exact literals."""

from __future__ import annotations

import operator
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from typing import Any, cast

from oc.core.canonical import canonical_bytes, digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.formal.finite_graph import Graph
from oc.formal.rational import bound, integer, rational
from oc.formal.reasons import FormalReason as Code

MAX_NODES = 256
MAX_DEPTH = 24
IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}", re.ASCII)


class Sort(StrEnum):
    INT = "INT"
    RAT = "RAT"
    ATOM = "ATOM"
    BOOL = "BOOL"
    SET = "SET"


type Value = bool | int | Fraction | str | frozenset[str]


@dataclass(frozen=True, slots=True)
class Term:
    op: str
    sort: Sort
    args: tuple[Term, ...] = ()
    detail: Value | None = None

    def canonical(self) -> list[Any]:
        return [
            self.op,
            self.sort.value,
            None if self.detail is None else render(self.detail),
            *[arg.canonical() for arg in self.args],
        ]


@dataclass(frozen=True, slots=True)
class Domain:
    sort: Sort
    members: tuple[Value, ...]


def render(value: Value) -> bool | str | list[str]:
    if isinstance(value, bool):
        return value
    if isinstance(value, frozenset):
        return sorted(value)
    return str(value)


def _invalid(detail: str) -> OcError:
    return OcError(Code.FORMAL_EXPRESSION_INVALID, detail)


def _name(value: Any) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise _invalid("an identifier has an invalid form")
    return value


def _literal(sort: Sort, value: Any) -> Value:
    if sort is Sort.INT:
        return integer(value)
    if sort is Sort.RAT:
        return rational(value)
    if sort is Sort.ATOM:
        return _name(value)
    if sort is Sort.BOOL and isinstance(value, bool):
        return value
    if sort is Sort.SET and isinstance(value, list) and len(value) <= 64:
        result = frozenset(_name(v) for v in value)
        if len(result) != len(value):
            raise _invalid("a set literal repeats an element")
        return result
    raise _invalid("the literal does not inhabit its declared sort")


class Context:
    def __init__(self, record: Any) -> None:
        validate(record, "v1/formal/math_context.schema.json")
        self.domains: dict[str, Domain] = {}
        self.graphs: dict[str, Graph] = {}
        for row in record["domains"]:
            name, sort = row["domain"], Sort(row["sort"])
            if name in self.domains:
                raise OcError(Code.FORMAL_DOMAIN_INVALID, "duplicate finite domain")
            members = tuple(_literal(sort, v) for v in row["members"])
            if len(set(members)) != len(members):
                raise OcError(Code.FORMAL_DOMAIN_INVALID, "a domain repeats a normalized value")
            self.domains[name] = Domain(
                sort, tuple(sorted(members, key=lambda x: canonical_bytes(render(x))))
            )
        for row in record["graphs"]:
            name = row["graph"]
            if name in self.graphs:
                raise _invalid("duplicate graph")
            self.graphs[name] = Graph.from_record(row["nodes"], row["edges"])
        self.digest = digest_object(
            "formal.math_context",
            {
                "domains": {
                    k: {"sort": v.sort.value, "members": [render(m) for m in v.members]}
                    for k, v in self.domains.items()
                },
                "graphs": {k: v.record() for k, v in self.graphs.items()},
            },
        )

    def term(self, document: Any) -> Term:
        return Compiler(self).parse(document, ())


NUMERIC = (Sort.INT, Sort.RAT)
UNARY = {
    "neg": (NUMERIC, None),
    "to_rat": ((Sort.INT,), Sort.RAT),
    "not": ((Sort.BOOL,), Sort.BOOL),
    "size": ((Sort.SET,), Sort.INT),
}
BINARY = {
    "sub": (NUMERIC, None),
    "lt": (NUMERIC, Sort.BOOL),
    "le": (NUMERIC, Sort.BOOL),
    "div": ((Sort.RAT,), Sort.RAT),
    "mod": ((Sort.INT,), Sort.INT),
    "divisible": ((Sort.INT,), Sort.BOOL),
    "implies": ((Sort.BOOL,), Sort.BOOL),
    "subset": ((Sort.SET,), Sort.BOOL),
}
COMMUTATIVE = {
    "add": NUMERIC,
    "mul": NUMERIC,
    "and": (Sort.BOOL,),
    "or": (Sort.BOOL,),
    "union": (Sort.SET,),
    "intersect": (Sort.SET,),
}
LITERALS = {
    "integer": Sort.INT,
    "rational": Sort.RAT,
    "boolean": Sort.BOOL,
    "atom": Sort.ATOM,
    "set": Sort.SET,
}


def _sorted(terms: Sequence[Term]) -> tuple[Term, ...]:
    return tuple(sorted(terms, key=lambda n: canonical_bytes(n.canonical())))


class Compiler:
    def __init__(self, context: Context) -> None:
        self.context = context
        self.nodes = 0

    def parse(
        self,
        raw: Any,
        env: tuple[tuple[str, Sort], ...],
        depth: int = 0,
    ) -> Term:
        self.nodes += 1
        if self.nodes > MAX_NODES or depth > MAX_DEPTH:
            raise OcError(Code.FORMAL_COMPUTATION_LIMIT, "expression exceeds the syntax bound")
        if not isinstance(raw, dict):
            raise _invalid("an expression must be an object")
        op = _name(raw.get("op"))
        fields = set(raw)
        match op:
            case name if name in LITERALS and fields == {"op", "value"}:
                sort = LITERALS[name]
                return Term(name, sort, detail=_literal(sort, raw["value"]))
            case "variable" if fields == {"op", "name"}:
                identifier = _name(raw["name"])
                for at, (name, sort) in enumerate(reversed(env)):
                    if name == identifier:
                        return Term("variable", sort, detail=at)
                raise _invalid("a variable is unbound")
            case "forall" | "exists" if fields == {"op", "bind", "domain", "body"}:
                binding, key = _name(raw["bind"]), _name(raw["domain"])
                domain = self.context.domains.get(key)
                if domain is None:
                    raise _invalid("a quantifier names an unregistered domain")
                if not domain.members:
                    raise OcError(
                        Code.FORMAL_VACUOUS_DOMAIN, "quantifier has an empty finite domain"
                    )
                clause = self.parse(raw["body"], (*env, (binding, domain.sort)), depth + 1)
                if clause.sort is not Sort.BOOL:
                    raise _invalid("a quantifier must bind a proposition")
                return Term(op, Sort.BOOL, (clause,), key)
            case "edge" | "reachable" if fields == {"op", "graph", "args"}:
                graph = _name(raw["graph"])
                if graph not in self.context.graphs:
                    raise _invalid("a term names an unregistered graph")
                args = self._args(raw["args"], env, depth, 2, 2)
                if any(arg.sort is not Sort.ATOM for arg in args):
                    raise _invalid("graph endpoints must be atoms")
                return Term(op, Sort.BOOL, args, graph)
            case _ if fields == {"op", "args"}:
                if op in UNARY:
                    args = self._args(raw["args"], env, depth, 1, 1)
                    return self._typed(op, args, *UNARY[op])
                if op in BINARY:
                    args = self._args(raw["args"], env, depth, 2, 2)
                    return self._typed(op, args, *BINARY[op])
                if op in COMMUTATIVE:
                    args = self._args(raw["args"], env, depth, 2, MAX_NODES)
                    flat = tuple(
                        child for arg in args for child in (arg.args if arg.op == op else (arg,))
                    )
                    return self._typed(op, _sorted(flat), COMMUTATIVE[op], None)
                if op in ("eq", "member"):
                    args = self._args(raw["args"], env, depth, 2, 2)
                    if op == "eq" and args[0].sort == args[1].sort:
                        return Term(op, Sort.BOOL, _sorted(args))
                    if op == "member" and tuple(arg.sort for arg in args) == (Sort.ATOM, Sort.SET):
                        return Term(op, Sort.BOOL, args)
                    raise _invalid("operands do not inhabit the required sort")
        raise _invalid("unknown expression operator or invalid fields")

    def _args(
        self,
        raw: Any,
        env: tuple[tuple[str, Sort], ...],
        depth: int,
        lower: int,
        upper: int,
    ) -> tuple[Term, ...]:
        if not isinstance(raw, list) or not lower <= len(raw) <= upper:
            raise _invalid("wrong number of expression arguments")
        return tuple(self.parse(arg, env, depth + 1) for arg in raw)

    @staticmethod
    def _typed(
        op: str, args: tuple[Term, ...], allowed: Sequence[Sort], result: Sort | None
    ) -> Term:
        sort = args[0].sort
        if sort not in allowed or any(arg.sort != sort for arg in args):
            raise _invalid("operands do not inhabit the same required sort")
        return Term(op, sort if result is None else result, args)


@dataclass(frozen=True, slots=True)
class Result:
    value: Value
    bindings: tuple[tuple[str, Value], ...] = ()


class Evaluator:
    def __init__(self, context: Context, budget: int) -> None:
        self.context = context
        self.remaining = budget
        self.used = 0

    def _charge(self, cost: int = 1) -> None:
        if self.remaining < cost:
            raise OcError(Code.FORMAL_COMPUTATION_LIMIT, "finite evaluation exhausted its budget")
        self.remaining -= cost
        self.used += cost

    def evaluate(self, node: Term, env: tuple[Value, ...] = ()) -> Result:
        self._charge()
        op = node.op
        if op in LITERALS:
            return Result(cast(Value, node.detail))
        if op == "variable":
            return Result(env[-cast(int, node.detail) - 1])
        if op in ("forall", "exists"):
            domain = cast(str, node.detail)
            decisive = op == "exists"
            for value in self.context.domains[domain].members:
                item = self.evaluate(node.args[0], (*env, value))
                if item.value is decisive:
                    return Result(decisive, ((domain, value), *item.bindings))
            return Result(not decisive)
        if op == "implies":
            condition = self.evaluate(node.args[0], env)
            return self.evaluate(node.args[1], env) if condition.value else Result(True)
        values = [self.evaluate(arg, env).value for arg in node.args]
        if op in ("edge", "reachable"):
            graph = self.context.graphs[cast(str, node.detail)]
            first, last = (cast(str, v) for v in values)
            graph.check_node(first)
            graph.check_node(last)
            if op == "edge":
                return Result(last in graph.edges[first])
            self._charge(len(graph.edges) + sum(map(len, graph.edges.values())))
            return Result(bool(graph.path(first, last)))
        value = _apply(op, values)
        if type(value) is int or isinstance(value, Fraction):
            bound(value)
        return Result(value)


COMPARISONS: Mapping[str, Callable[[Any, Any], bool]] = {
    "eq": operator.eq,
    "lt": operator.lt,
    "le": operator.le,
    "subset": operator.le,
    "member": lambda item, group: item in group,
}


def _apply(op: str, values: list[Value]) -> Value:
    first = values[0]
    if op in COMPARISONS:
        return COMPARISONS[op](first, values[1])
    if op == "size":
        return len(cast(frozenset[str], first))
    if op == "not":
        return not first
    if op == "and":
        return all(values)
    if op == "or":
        return any(values)
    if op in ("union", "intersect"):
        sets = cast(list[frozenset[str]], values)
        if op == "union":
            return sets[0].union(*sets[1:])
        return sets[0].intersection(*sets[1:])
    if op == "to_rat":
        return Fraction(cast(int, first))
    if op in ("mod", "divisible"):
        divisor = cast(int, values[1])
        if divisor <= 0:
            raise OcError(
                Code.FORMAL_EXPRESSION_UNDEFINED, "Euclidean remainder needs a positive divisor"
            )
        rem = cast(int, first) % divisor
        return rem if op == "mod" else rem == 0
    numbers = cast(list[int | Fraction], values)
    if op == "add":
        return sum(numbers)
    if op == "neg":
        return -numbers[0]
    if op == "sub":
        return numbers[0] - numbers[1]
    if op == "div":
        if numbers[1] == 0:
            raise OcError(Code.FORMAL_EXPRESSION_UNDEFINED, "division by zero")
        return cast(Fraction, numbers[0]) / cast(Fraction, numbers[1])
    if op == "mul":
        result: int | Fraction = 1
        for number in numbers:
            result *= number
            bound(result)
        return result
    raise _invalid("unsupported operation")


def evaluate_case(case: Any) -> dict[str, Any]:
    check_version(case)
    validate(case, "v1/formal/math_case.schema.json")
    context = Context(case["context"])
    assumptions = [context.term(raw) for raw in case["assumptions"]]
    if any(term.sort is not Sort.BOOL for term in assumptions):
        raise _invalid("every premise must be a proposition")
    target = context.term(case["expression"])
    machine = Evaluator(context, case["max_operations"])
    report = {
        "schema_version": "1.0",
        "case_digest": digest_object("formal.math_case", case),
        "context_digest": context.digest,
        "expression_digest": digest_object("formal.expression", target.canonical()),
        "normal_form": target.canonical(),
        "sort": target.sort.value,
        "value": None,
        "bindings": [],
        "scope": {
            "domain_sizes": {name: len(domain.members) for name, domain in context.domains.items()},
            "graph_sizes": {name: len(graph.edges) for name, graph in context.graphs.items()},
            "premises": len(assumptions),
            "quantification": "DECLARED_FINITE_DOMAINS",
        },
        "standing": "UNKNOWN",
    }
    try:
        for index, premise in enumerate(assumptions):
            if machine.evaluate(premise).value is False:
                return report | {
                    "status": "NO_DECISION",
                    "reason": Code.FORMAL_ASSUMPTIONS_CONFLICT.value,
                    "failed_assumption": index,
                    "operations": machine.used,
                }
        value = machine.evaluate(target)
    except OcError as error:
        return report | {
            "status": "NO_DECISION",
            "reason": str(error.code),
            "operations": machine.used,
        }
    return report | {
        "status": "COUNTEREXAMPLE" if value.value is False else "CHECKED",
        "standing": "CHECKED_INSTANCE",
        "value": render(value.value),
        "operations": machine.used,
        "bindings": [{"domain": name, "value": render(item)} for name, item in value.bindings],
    }
