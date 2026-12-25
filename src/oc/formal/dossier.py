"""Loads a claim dossier and checks that its parts fit together."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.formal.reasons import FormalReason
from oc.systems.evidence import Register

CONTRACT = "v1/formal/dossier.schema.json"

type Row = Mapping[str, Any]


def _index(rows: Iterable[Row], key: str, where: str) -> dict[str, Row]:
    found: dict[str, Row] = {}
    for row in rows:
        if row[key] in found:
            raise OcError(Reason.DUPLICATE_ID, "two items share an ID", where=where)
        found[row[key]] = row
    return found


class Dossier:
    def __init__(self, document: Any, sources: Register) -> None:
        check_version(document)
        validate(document, CONTRACT)
        self.document: Row = document
        self.sources = sources
        self.digest = digest_object("formal.dossier", document)
        self.domains = _index(document["domains"], "domain_id", "/domains")
        self.symbols = _index(document["symbols"], "symbol_id", "/symbols")
        self.statements = _index(document["statements"], "statement_id", "/statements")
        self.steps = _index(document["steps"], "step_id", "/steps")
        self.evidence = _index(document["evidence"], "evidence_id", "/evidence")
        self.obligations = _index(document["obligations"], "obligation_id", "/obligations")
        self._check_domains()
        self._check_references()
        self.order = self._ordered()

    def _known(self, name: str | None, table: Mapping[str, Row], where: str) -> None:
        if name is not None and name not in table:
            raise OcError(
                FormalReason.FORMAL_REFERENCE_UNKNOWN,
                "a name refers to nothing in this dossier",
                where=where,
            )

    def _check_domains(self) -> None:
        for name, domain in self.domains.items():
            self._known(domain["subset_of"], self.domains, "/domains")
            if domain["size"] is not None and domain["extent"] != "FINITE":
                raise OcError(
                    FormalReason.FORMAL_DOMAIN_INVALID,
                    "only a finite domain has a size",
                    where="/domains",
                )
            seen = {name}
            above = domain["subset_of"]
            while above is not None:
                if above in seen:
                    raise OcError(
                        FormalReason.FORMAL_DOMAIN_INVALID,
                        "a domain contains itself",
                        where="/domains",
                    )
                seen.add(above)
                self._known(above, self.domains, "/domains")
                above = self.domains[above]["subset_of"]

    def _check_references(self) -> None:
        for symbol in self.symbols.values():
            self._known(symbol["domain_id"], self.domains, "/symbols")
        for name, item in self.statements.items():
            where = f"/statements/{name}"
            for bound in item["quantifiers"]:
                self._known(bound["symbol_id"], self.symbols, where)
                self._known(bound["domain_id"], self.domains, where)
            for evidence in item["evidence"]:
                self._known(evidence, self.evidence, where)
            self.sources.check(item["citations"], where)
        for name, step in self.steps.items():
            where = f"/steps/{name}"
            for given in step["inputs"]:
                self._known(given["statement_id"], self.statements, where)
            self._known(step["output"], self.statements, where)
            for evidence in step["evidence"]:
                self._known(evidence, self.evidence, where)
            self.sources.check(step["citations"], where)
        for item in self.evidence.values():
            for domain in item["covers"]:
                self._known(domain, self.domains, "/evidence")
                if self.domains[domain]["extent"] != "FINITE":
                    raise OcError(
                        FormalReason.FORMAL_DOMAIN_INVALID,
                        "a run cannot cover a domain that is not finite",
                        where="/evidence",
                    )
        for item in self.obligations.values():
            self._known(item["statement_id"], self.statements, "/obligations")
            for evidence in item["evidence"]:
                self._known(evidence, self.evidence, "/obligations")
            self.sources.check(item["citations"], "/obligations")

    def steps_to(self, statement_id: str) -> list[Row]:
        return [step for step in self.steps.values() if step["output"] == statement_id]

    def inputs(self, statement_id: str) -> set[str]:
        """Everything a statement rests on directly. Unknown premises are left out."""
        named = {i["statement_id"] for s in self.steps_to(statement_id) for i in s["inputs"]}
        premises = {p["statement_id"] for p in self.statements[statement_id]["premises"]}
        return named | (premises & self.statements.keys())

    def _ordered(self) -> list[str]:
        """Inputs before outputs. A claim that supports itself has no order."""
        order: list[str] = []
        waiting = {name: self.inputs(name) for name in self.statements}
        while waiting:
            ready = sorted(name for name, needs in waiting.items() if not needs & waiting.keys())
            if not ready:
                raise OcError(
                    FormalReason.FORMAL_DEPENDENCY_CYCLE,
                    "some statements depend on themselves",
                    where="/steps",
                )
            order += ready
            for name in ready:
                del waiting[name]
        return order

    def statement_digest(self, statement_id: str) -> str:
        return statement_digest(self.document, statement_id)

    def empty(self, name: str) -> bool:
        """Whether the domain, or one that contains it, has no elements."""
        here: str | None = name
        while here is not None:
            if self.domains[here]["size"] == 0:
                return True
            here = self.domains[here]["subset_of"]
        return False

    def within(self, inner: str, outer: str) -> bool:
        """Whether `inner` is recorded as `outer` or as a part of it."""
        here: str | None = inner
        while here is not None:
            if here == outer:
                return True
            here = self.domains[here]["subset_of"]
        return False


def statement_digest(document: Row, statement_id: str) -> str:
    """Identifies what a statement says, including the domains it ranges over.

    Standing, citations and evidence are left out: new evidence for the same
    statement does not change what follows from it.
    """
    item = next(s for s in document["statements"] if s["statement_id"] == statement_id)
    names = {bound["domain_id"] for bound in item["quantifiers"]}
    symbols = {bound["symbol_id"] for bound in item["quantifiers"]}
    return digest_object(
        "formal.statement",
        {
            "text": item["text"],
            "predicate": item["predicate"],
            "quantifiers": item["quantifiers"],
            "premises": sorted(item["premises"], key=lambda p: str(p["statement_id"])),
            "domains": sorted(
                (d for d in document["domains"] if d["domain_id"] in names),
                key=lambda d: str(d["domain_id"]),
            ),
            "symbols": sorted(
                (s for s in document["symbols"] if s["symbol_id"] in symbols),
                key=lambda s: str(s["symbol_id"]),
            ),
        },
    )


def with_pins(document: Row) -> dict[str, Any]:
    """Pin every premise and input to its present wording.

    Use it after the dependent statements have been read again. Pinning
    records that reading; it does not replace it.
    """
    pinned = json.loads(json.dumps(document))
    names = [item["statement_id"] for item in pinned["statements"]]
    # Pins are part of a digest, so repeat until they settle. Chains are at
    # most as long as the number of statements.
    for _ in range(len(names) + 1):
        digests = {name: statement_digest(pinned, name) for name in names}
        uses = [p for item in pinned["statements"] for p in item["premises"]]
        uses += [given for step in pinned["steps"] for given in step["inputs"]]
        stale = [
            use
            for use in uses
            if use["statement_id"] in digests and use["pinned"] != digests[use["statement_id"]]
        ]
        if not stale:
            break
        for use in stale:
            use["pinned"] = digests[use["statement_id"]]
    return dict(pinned)
