"""Works out what the recorded evidence supports for each statement.

A review reads records. It does not prove anything and it never raises a
statement above the standing its author declared.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

from oc.core.canonical import digest_object
from oc.core.errors import OcError
from oc.formal.checker_scope import matches_claim
from oc.formal.dossier import Dossier, Row
from oc.formal.inference import follows as typed_follows
from oc.formal.inference import incompatible
from oc.formal.reasons import FormalReason as Code
from oc.formal.records import is_builtin_enumeration, is_expected, matches_enumeration
from oc.systems.evidence import Citation

RANK = {
    "UNKNOWN": 0,
    "CONJECTURE": 0,
    "BOUNDED_OBSERVATION": 1,
    "CHECKED_INSTANCE": 2,
    "CITED_THEOREM": 3,
    "STIPULATED": 4,
}
GROUPS = {
    "STIPULATED": "stipulated",
    "CITED_THEOREM": "cited_theorems",
    "CHECKED_INSTANCE": "checked_instances",
    "BOUNDED_OBSERVATION": "bounded_observations",
    "CONJECTURE": "conjectures",
    "UNKNOWN": "unknown",
}
# These leave a question open. Every other code says that something is wrong.
OPEN = frozenset(
    (
        Code.FORMAL_SOURCE_MISSING,
        Code.FORMAL_PRIMARY_NOT_RETRIEVED,
        Code.FORMAL_EVIDENCE_MISSING,
        Code.FORMAL_STEP_UNSUPPORTED,
        Code.FORMAL_OBLIGATION_OPEN,
        Code.FORMAL_DOMAIN_UNKNOWN,
        Code.FORMAL_VERSION_UNKNOWN,
        Code.FORMAL_BOUNDS_UNKNOWN,
        Code.FORMAL_CASES_UNKNOWN,
        Code.FORMAL_PROPERTY_UNKNOWN,
        Code.FORMAL_WITNESS_MISSING,
        Code.FORMAL_INPUT_UNSUPPORTED,
        Code.FORMAL_PROOF_CITATION_REQUIRED,
        Code.FORMAL_RUN_EXPECTED,
    )
)
ALWAYS = frozenset(
    (
        Code.FORMAL_EXCEPTION_WITNESSED,
        Code.FORMAL_PREMISE_MISSING,
        Code.FORMAL_QUANTIFIER_CONFLICT,
        Code.FORMAL_DOMAIN_WIDENED,
        Code.FORMAL_RECORD_CONFLICT,
        Code.FORMAL_RECORD_SOURCE_MISMATCH,
        Code.FORMAL_RECORD_SCOPE_MISMATCH,
        Code.FORMAL_INFERENCE_INVALID,
    )
)
INVALID = frozenset((Code.FORMAL_PREMISE_CHANGED, Code.FORMAL_PREMISE_WITHDRAWN))


@dataclass(slots=True)
class Finding:
    state: str = "SUPPORTED"
    standing: str = "UNKNOWN"
    assumptions: set[str] = field(default_factory=set)
    depends_on: set[str] = field(default_factory=set)
    caused_by: set[str] = field(default_factory=set)
    codes: set[Code] = field(default_factory=set)


class _Review:
    def __init__(self, dossier: Dossier, withdrawn: Collection[str]) -> None:
        self.dossier = dossier
        self.withdrawn = set(withdrawn)
        if self.withdrawn - dossier.statements.keys():
            raise OcError(Code.FORMAL_REFERENCE_UNKNOWN, "a withdrawn statement is not here")
        self.findings: dict[str, Finding] = {}
        self.record_codes: dict[str, set[Code]] = {}
        for evidence_id, evidence in dossier.evidence.items():
            record = evidence["record"]
            if is_builtin_enumeration(record):
                matched = matches_enumeration(record)
                self.record_codes[evidence_id] = set() if matched else {Code.FORMAL_RECORD_CONFLICT}
            else:
                _, source_problem = dossier.record_source(record)
                self.record_codes[evidence_id] = (
                    set() if source_problem is None else {source_problem}
                )
        for name in dossier.order:
            self.findings[name] = self.judge(name)

    # --- one statement

    def judge(self, name: str) -> Finding:
        item = self.dossier.statements[name]
        found = Finding()
        self.premises(name, item, found)
        if name in self.withdrawn:
            found.codes.add(Code.FORMAL_PREMISE_WITHDRAWN)
            found.caused_by.add(name)
        self.quantifiers(item, found)
        declared = item["standing"]
        reached = self.reached(name, item, found)
        if declared in ("CONJECTURE", "UNKNOWN"):
            # Nothing is claimed, so missing support is not a fault.
            found.standing = declared
            found.codes -= {Code.FORMAL_EVIDENCE_MISSING, Code.FORMAL_SOURCE_MISSING}
        else:
            found.standing = declared if RANK[reached] >= RANK[declared] else reached
        self.check_assumptions(found)
        for obligation in self.dossier.obligations.values():
            if obligation["statement_id"] == name:
                if not self.discharged(obligation):
                    found.codes.add(Code.FORMAL_OBLIGATION_OPEN)
        found.codes |= self.broken(self.dossier.evidence_for(name), name)
        self.settle(found, declared)
        return found

    def broken(self, evidence: Collection[str], statement: str) -> set[Code]:
        """An exception counts wherever the dossier refers to it."""
        codes: set[Code] = set()
        for name in evidence:
            item = self.dossier.evidence[name]
            record = item["record"]
            codes |= self.record_codes[name] & ALWAYS
            if record.get("scope") is not None and not matches_claim(
                record, self.dossier.statement_digest(statement), item["covers"]
            ):
                codes.add(Code.FORMAL_RECORD_SCOPE_MISMATCH)
                continue
            if record["outcome"] == "VIOLATED" and not is_expected(record):
                codes.add(Code.FORMAL_EXCEPTION_WITNESSED)
            if record["outcome"] == "PASSED" and record["witness"] is not None:
                codes.add(Code.FORMAL_RECORD_CONFLICT)
        return codes

    def check_assumptions(self, found: Finding) -> None:
        for assumption in found.assumptions:
            item = self.dossier.statements[assumption]
            declared = found.assumptions.intersection(item.get("incompatible_with", ()))
            if declared:
                found.codes.add(Code.FORMAL_ASSUMPTIONS_CONFLICT)
                found.caused_by.update({assumption, *declared})

        clashes = incompatible(
            (name, self.dossier.terms[name])
            for name in found.assumptions
            if name in self.dossier.terms
        )
        if clashes:
            found.codes.add(Code.FORMAL_ASSUMPTIONS_CONFLICT)
            found.caused_by |= clashes

    def settle(self, found: Finding, declared: str) -> None:
        if found.codes & INVALID:
            found.state = "INVALIDATED"
        elif found.codes - OPEN:
            found.state = "REJECTED"
        elif found.codes or declared in ("CONJECTURE", "UNKNOWN"):
            found.state = "OPEN"
        if found.codes - OPEN - {Code.FORMAL_BOUNDED_PROMOTION}:
            found.standing = "UNKNOWN"

    def premises(self, name: str, item: Row, found: Finding) -> None:
        for premise in item["premises"]:
            source = premise["statement_id"]
            if source not in self.dossier.statements:
                found.codes.add(Code.FORMAL_PREMISE_MISSING)
                continue
            self.rely(premise, found)
        if item["role"] == "ASSUMPTION":
            found.assumptions.add(name)

    def inherit(self, name: str, found: Finding) -> None:
        """A problem below a statement is a problem of the statement."""
        below = self.findings[name]
        found.assumptions |= below.assumptions
        found.depends_on |= below.depends_on | {name}
        if below.state == "INVALIDATED":
            found.codes |= below.codes & INVALID
            found.caused_by |= below.caused_by or {name}
        elif below.state in ("REJECTED", "OPEN"):
            found.codes.add(Code.FORMAL_INPUT_UNSUPPORTED)
            found.caused_by |= below.caused_by or {name}

    def rely(self, use: Row, found: Finding) -> None:
        source = use["statement_id"]
        self.inherit(source, found)
        if self.dossier.statement_digest(source) != use["pinned"]:
            found.codes.add(Code.FORMAL_PREMISE_CHANGED)
            found.caused_by.add(source)

    def quantifiers(self, item: Row, found: Finding) -> None:
        bound = [q["symbol_id"] for q in item["quantifiers"]]
        if len(bound) != len(set(bound)):
            found.codes.add(Code.FORMAL_QUANTIFIER_CONFLICT)
        for quantifier in item["quantifiers"]:
            domain = self.dossier.domains[quantifier["domain_id"]]
            symbol = self.dossier.symbols[quantifier["symbol_id"]]
            if not self.dossier.within(quantifier["domain_id"], symbol["domain_id"]):
                found.codes.add(Code.FORMAL_DOMAIN_WIDENED)
            if self.dossier.empty(quantifier["domain_id"]):
                found.codes.add(Code.FORMAL_VACUOUS_DOMAIN)
            elif domain["extent"] == "UNKNOWN":
                found.codes.add(Code.FORMAL_DOMAIN_UNKNOWN)

    # --- what the evidence reaches

    def reached(self, name: str, item: Row, found: Finding) -> str:
        """The strongest standing that any one line of support carries."""
        if item["standing"] == "STIPULATED":
            if item["role"] in ("DEFINITION", "ASSUMPTION"):
                return "STIPULATED"
            found.codes.add(Code.FORMAL_EVIDENCE_MISSING)
            return "UNKNOWN"
        # For any other standing, citations only document how a run was set up.
        cited = item["standing"] == "CITED_THEOREM" and item["citations"]
        lines = [self.cited(item["citations"])] if cited else []
        lines += [self.recorded(item, evidence) for evidence in item["evidence"]]
        lines += [self.derived(item, step, found) for step in self.dossier.steps_to(name)]
        declared = RANK[item["standing"]]
        for _, codes in lines:
            # These count even if another line of support looks sound.
            found.codes |= codes & ALWAYS
        if not any(RANK[reached] >= declared and not codes for reached, codes in lines):
            found.codes |= {code for _, codes in lines for code in codes}
        best = max((r for r, _ in lines), key=RANK.__getitem__, default="UNKNOWN")
        if not lines:
            missing = item["standing"] == "CITED_THEOREM"
            found.codes.add(Code.FORMAL_SOURCE_MISSING if missing else Code.FORMAL_EVIDENCE_MISSING)
        elif RANK[best] < declared and best in ("BOUNDED_OBSERVATION", "CHECKED_INSTANCE"):
            found.codes.add(Code.FORMAL_BOUNDED_PROMOTION)
        return best

    def cited(self, citations: list[Row]) -> tuple[str, set[Code]]:
        level = self.dossier.sources.level(Citation.from_dict(c) for c in citations)
        if level == "PRIMARY":
            return "CITED_THEOREM", set()
        return "UNKNOWN", {Code.FORMAL_PRIMARY_NOT_RETRIEVED}

    def recorded(self, item: Row, evidence_id: str) -> tuple[str, set[Code]]:
        evidence = self.dossier.evidence[evidence_id]
        record = evidence["record"]
        codes = set(self.record_codes[evidence_id])
        if record.get("scope") is not None and not matches_claim(
            record, self.dossier.statement_digest(item["statement_id"]), evidence["covers"]
        ):
            return "UNKNOWN", codes | {Code.FORMAL_RECORD_SCOPE_MISMATCH}
        if is_expected(record):
            return "UNKNOWN", codes | {Code.FORMAL_RUN_EXPECTED}
        if record["outcome"] == "VIOLATED":
            codes.add(Code.FORMAL_EXCEPTION_WITNESSED)
            if record["witness"] is None:
                codes.add(Code.FORMAL_WITNESS_MISSING)
            return "UNKNOWN", codes
        if record["outcome"] == "TIMEOUT":
            return "UNKNOWN", codes | {Code.FORMAL_TIMEOUT_NOT_PROOF}
        if record["outcome"] != "PASSED":
            return "UNKNOWN", codes | {Code.FORMAL_RUN_NOT_PASSED}
        if record["cases"] == 0:
            return "UNKNOWN", codes | {Code.FORMAL_VACUOUS_RUN}
        if record["witness"] is not None:
            # It reports an exception and no exception.
            return "UNKNOWN", codes | {Code.FORMAL_RECORD_CONFLICT}
        if record["checker_version"] is None:
            codes.add(Code.FORMAL_VERSION_UNKNOWN)
        if record["property"] is None:
            codes.add(Code.FORMAL_PROPERTY_UNKNOWN)
        proof = record["kind"] == "PROOF_CHECK"
        if (
            proof
            and not record["bounds"]
            and not evidence["covers"]
            and record["exhaustive"] is not False
        ):
            # A reported checker pass and a primary citation serve different roles.
            return "UNKNOWN", codes | {Code.FORMAL_PROOF_CITATION_REQUIRED}
        if codes & {
            Code.FORMAL_RECORD_CONFLICT,
            Code.FORMAL_SOURCE_MISSING,
            Code.FORMAL_RECORD_SOURCE_MISMATCH,
        }:
            return "UNKNOWN", codes
        if record["cases"] is None:
            codes.add(Code.FORMAL_CASES_UNKNOWN)
        if not record["bounds"]:
            codes.add(Code.FORMAL_BOUNDS_UNKNOWN)
        if codes:
            # Something passed, but what it covers cannot be told.
            return "BOUNDED_OBSERVATION", codes
        covered = all(
            self.dossier.domains[q["domain_id"]]["extent"] == "FINITE"
            and any(self.dossier.within(q["domain_id"], c) for c in evidence["covers"])
            for q in item["quantifiers"]
        )
        if record["exhaustive"] and item["quantifiers"] and covered:
            return "CHECKED_INSTANCE", codes
        return "BOUNDED_OBSERVATION", codes

    def derived(self, item: Row, step: Row, found: Finding) -> tuple[str, set[Code]]:
        codes: set[Code] = set()
        ranks = []
        needed: set[str] = set()
        for given in step["inputs"]:
            source = given["statement_id"]
            self.rely(given, found)
            below = self.findings[source]
            needed |= below.assumptions
            ranks.append(below.standing)
            if RANK[below.standing] == 0 and below.state != "INVALIDATED":
                codes.add(Code.FORMAL_INPUT_UNSUPPORTED)
            if source not in self.dossier.terms and item["statement_id"] not in self.dossier.terms:
                codes |= self.follows(self.dossier.statements[source], item)
        stated = {
            assumption
            for premise in item["premises"]
            if premise["statement_id"] in self.findings
            for assumption in self.findings[premise["statement_id"]].assumptions
        }
        if needed - stated:
            # The conclusion hides an assumption that its inputs rest on.
            codes.add(Code.FORMAL_PREMISE_MISSING)
            found.caused_by |= needed - stated
        target = self.dossier.terms.get(item["statement_id"])
        inputs = [self.dossier.terms.get(given["statement_id"]) for given in step["inputs"]]
        typed = (
            "inference" in step or target is not None or any(term is not None for term in inputs)
        )
        if typed:
            rule = step.get("inference")
            if rule is None:
                codes.add(Code.FORMAL_STEP_UNSUPPORTED)
            elif (
                target is None
                or any(term is None for term in inputs)
                or not typed_follows(rule, [term for term in inputs if term is not None], target)
            ):
                codes.add(Code.FORMAL_INFERENCE_INVALID)
        if step["evidence"]:
            for evidence in step["evidence"]:
                reached, more = self.recorded(item, evidence)
                codes |= more
                ranks.append(reached)
        elif not step["citations"]:
            if typed:
                # A checked logical rule alone gives no new primary theorem citation.
                ranks.append("CHECKED_INSTANCE")
            else:
                codes.add(Code.FORMAL_STEP_UNSUPPORTED)
        else:
            reached, more = self.cited(step["citations"])
            codes |= more
            ranks.append(reached)
        if codes:
            return "UNKNOWN", codes
        weakest = min(ranks, key=RANK.__getitem__)
        return ("CITED_THEOREM" if weakest == "STIPULATED" else weakest), codes

    def follows(self, source: Row, target: Row) -> set[Code]:
        """Compare quantifiers when both statements are about the same property."""
        if source["predicate"] is None or source["predicate"] != target["predicate"]:
            return set()
        codes: set[Code] = set()
        before = {q["symbol_id"]: (at, q) for at, q in enumerate(source["quantifiers"])}
        after = {q["symbol_id"]: (at, q) for at, q in enumerate(target["quantifiers"])}
        for name, (_, new) in after.items():
            if name not in before:
                continue
            old = before[name][1]
            if (old["kind"], new["kind"]) == ("EXISTS", "FORALL"):
                codes.add(Code.FORMAL_QUANTIFIER_CONFLICT)
            elif old["kind"] == "EXISTS":
                # A thing found in one set need not be in a smaller one.
                if not self.dossier.within(old["domain_id"], new["domain_id"]):
                    codes.add(Code.FORMAL_QUANTIFIER_CONFLICT)
            else:
                if not self.dossier.within(new["domain_id"], old["domain_id"]):
                    codes.add(Code.FORMAL_DOMAIN_WIDENED)
                domain = self.dossier.domains[new["domain_id"]]
                if new["kind"] == "EXISTS" and domain["extent"] == "FINITE" and not domain["size"]:
                    # "Every" gives "some" only if there is one.
                    codes.add(Code.FORMAL_DOMAIN_UNKNOWN)
        if before.keys() != after.keys():
            # The same property with other variables bound cannot be compared.
            codes.add(Code.FORMAL_QUANTIFIER_CONFLICT)
        shared = before.keys() & after.keys()
        for one in shared:
            for two in shared:
                # "For every x some y" does not give "one y for every x".
                if (
                    before[one][1]["kind"] == after[one][1]["kind"] == "FORALL"
                    and before[two][1]["kind"] == after[two][1]["kind"] == "EXISTS"
                    and before[one][0] < before[two][0]
                    and after[two][0] < after[one][0]
                ):
                    codes.add(Code.FORMAL_QUANTIFIER_CONFLICT)
        return codes

    def discharged(self, obligation: Row) -> bool:
        """Only a complete check or a primary source closes an obligation."""
        if obligation["state"] != "DISCHARGED" or self.broken(
            obligation["evidence"], obligation["statement_id"]
        ):
            return False
        item = self.dossier.statements[obligation["statement_id"]]
        lines = [self.recorded(item, evidence) for evidence in obligation["evidence"]]
        if obligation["citations"]:
            lines.append(self.cited(obligation["citations"]))
        needed = "CITED_THEOREM" if item["standing"] == "CITED_THEOREM" else "CHECKED_INSTANCE"
        return any(RANK[reached] >= RANK[needed] and not codes for reached, codes in lines)


def review(dossier: Dossier, withdrawn: Collection[str] = ()) -> dict[str, Any]:
    """`withdrawn` asks what is left if those statements no longer hold."""
    work = _Review(dossier, withdrawn)
    sheet: dict[str, list[dict[str, Any]]] = {name: [] for name in GROUPS.values()}
    linked: dict[str, list[str]] = {name: [] for name in dossier.evidence}
    for name in dossier.statements:
        item, found = dossier.statements[name], work.findings[name]
        evidence_ids = dossier.evidence_for(name)
        for evidence_id in evidence_ids:
            linked[evidence_id].append(name)
        typed_scope: dict[str, Any] = {}
        if name in dossier.terms:
            typed_scope = {
                "typed_scope": {
                    "context_digest": dossier.context_digest,
                    "expression_digest": digest_object(
                        "formal.expression", dossier.terms[name].canonical()
                    ),
                    "inferences": [
                        {"step_id": step["step_id"], "rule": step.get("inference")}
                        for step in dossier.steps_to(name)
                    ],
                }
            }
        sheet[GROUPS[item["standing"]]].append(
            {
                "statement_id": name,
                "role": item["role"],
                "text": item["text"],
                "declared": item["standing"],
                "state": found.state,
                "supported_standing": found.standing,
                "conditional_on": sorted(found.assumptions - {name}),
                "depends_on": sorted(found.depends_on),
                "caused_by": sorted(found.caused_by),
                "bounds": [
                    {"evidence_id": evidence, **bound}
                    for evidence in evidence_ids
                    for bound in dossier.evidence[evidence]["record"]["bounds"]
                ],
                "reason_codes": sorted(code.value for code in found.codes),
            }
            | typed_scope
        )
    exceptions = []
    records = []
    for evidence_id, evidence in dossier.evidence.items():
        record = evidence["record"]
        source, _ = dossier.record_source(record)
        about = linked[evidence_id]
        records.append(
            {
                "evidence_id": evidence_id,
                "statements": about,
                "record_digest": digest_object("formal.verification_record", record),
                "record": record,
                "covers": evidence["covers"],
                **({"registered_source": source.to_dict()} if source else {}),
                "provenance_reason_codes": sorted(
                    code.value for code in work.record_codes[evidence_id]
                ),
            }
        )
        if is_expected(record) or (record["outcome"] != "VIOLATED" and record["witness"] is None):
            continue
        exceptions.append(
            {
                "evidence_id": evidence_id,
                "statements": about,
                "witness": record["witness"],
                "bounds": record["bounds"],
                "recorded_outcome": record["outcome"],
                "context": f"{record['checker']}: {record['property'] or 'property not recorded'}",
                "premises": sorted(
                    {p["statement_id"] for n in about for p in dossier.statements[n]["premises"]}
                ),
            }
        )
    return {
        "schema_version": "1.0",
        "dossier_id": dossier.document["dossier_id"],
        "dossier_digest": dossier.digest,
        "evidence_register_digest": dossier.sources.digest,
        "withdrawn": sorted(work.withdrawn),
        "sheet": sheet,
        "exceptions": exceptions,
        "verification_records": records,
        "open_obligations": [
            {
                "obligation_id": name,
                "statement_id": item["statement_id"],
                "text": item["text"],
                "state": "UNSUPPORTED" if item["state"] == "UNSUPPORTED" else "OPEN",
            }
            for name, item in dossier.obligations.items()
            if not work.discharged(item)
        ],
        "truth": "NOT_ESTABLISHED",
    }
