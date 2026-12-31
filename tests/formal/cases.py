"""Builds the synthetic dossiers and records. All of them are invented.

Run `python tests/formal/cases.py` to rewrite the committed files; a test
fails if they differ from what this file builds.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import digest_bytes, pretty
from oc.formal.dossier import with_pins
from oc.formal.records import enumerate_majorities

type Doc = dict[str, Any]

TEXT = b"Lemma. Every two majorities of one set share a member.\nNotes from a reader.\n"
CHECKER_OUTPUT = b"Invented checker 1.2: synthetic test output for formal review.\n"
PROOF_ARTIFACT = b"Synthetic proof artifact reference for adapter tests. No proof ran.\n"
LINE_1 = [
    {
        "source_id": "src.invented",
        "locator": {
            "start_line": 1,
            "end_line": 1,
            "span_digest": digest_bytes(TEXT.split(b"\n")[0]),
        },
    }
]
LINE_2 = [
    {
        "source_id": "src.notes",
        "locator": {
            "start_line": 2,
            "end_line": 2,
            "span_digest": digest_bytes(TEXT.split(b"\n")[1]),
        },
    }
]


def register() -> Doc:
    def entry(name: str, role: str) -> Doc:
        return {
            "source": {
                "source_id": name,
                "project": "onconsensus",
                "kind": "repository_file",
                "repository": "onConsensus/synthetic",
                "revision": "fixture:formal-v1",
                "path": "lemma.txt",
                "digest": digest_bytes(TEXT),
                "sensitivity": "public",
            },
            "title": "Invented lemma",
            "edition": "Fixture 1",
            "role": role,
        }

    return {
        "schema_version": "1.0",
        "register_version": "synthetic-1",
        "sources": [
            entry("src.invented", "PRIMARY"),
            entry("src.notes", "SECONDARY"),
            {
                "source": source(CHECKER_OUTPUT, "checker.txt")
                | {"source_id": "src.checker-result"},
                "title": "Synthetic checker output",
                "edition": "Fixture 1",
                "role": "EVIDENCE",
            },
        ],
        "works": [],
    }


def domain(
    name: str, extent: str = "FINITE", size: int | None = None, of: str | None = None
) -> Doc:
    return {
        "domain_id": name,
        "description": f"Invented domain {name}",
        "extent": extent,
        "size": size,
        "subset_of": of,
    }


def symbol(name: str, over: str) -> Doc:
    return {"symbol_id": name, "notation": name, "meaning": "An element", "domain_id": over}


def uses(*names: str) -> list[Doc]:
    return [{"statement_id": name, "pinned": "sha256:" + "0" * 64} for name in names]


def statement(name: str, standing: str, **changes: Any) -> Doc:
    quantifiers = [
        {"kind": kind, "symbol_id": of, "domain_id": over}
        for kind, of, over in changes.pop("over", ())
    ]
    return {
        "statement_id": name,
        "role": "CONCLUSION",
        "standing": standing,
        "text": f"Invented statement {name}",
        "predicate": None,
        "quantifiers": quantifiers,
        "premises": uses(*changes.pop("given", ())),
        "citations": [],
        "evidence": [],
    } | changes


def assumption(name: str) -> Doc:
    return statement(name, "STIPULATED", role="ASSUMPTION")


def step(output: str, *inputs: str, **changes: Any) -> Doc:
    return {
        "step_id": f"to-{output}",
        "inputs": uses(*inputs),
        "output": output,
        "justification": "Invented reason",
        "citations": LINE_1,
        "evidence": [],
    } | changes


def record(**changes: Any) -> Doc:
    return {
        "schema_version": "1.0",
        "record_id": "run",
        "kind": "MODEL_CHECK",
        "checker": "Invented checker",
        "checker_version": "1.2",
        "source": {
            "source_id": "src.checker-result",
            "path": "checker.txt",
            "digest": digest_bytes(CHECKER_OUTPUT),
            "revision": "fixture:formal-v1",
        },
        "property": "Invented property",
        "bounds": [{"name": "members", "value": "3"}],
        "exhaustive": True,
        "outcome": "PASSED",
        "cases": 9,
        "witness": None,
        "reason_codes": [],
    } | changes


def evidence(name: str, found: Doc, *covers: str) -> Doc:
    return {"evidence_id": name, "record": found, "covers": list(covers)}


def obligation(about: str, **changes: Any) -> Doc:
    return {
        "obligation_id": f"about-{about}",
        "statement_id": about,
        "text": "Invented obligation",
        "state": "OPEN",
        "evidence": [],
        "citations": [],
    } | changes


DOMAINS = [
    domain("all", "INFINITE"),
    domain("three", size=3, of="all"),
    domain("two", size=2, of="three"),
    domain("none", size=0, of="all"),
    domain("vague", "UNKNOWN", of="all"),
]
SYMBOLS = [symbol("x", "all"), symbol("y", "all")]


def dossier(statements: list[Doc], **changes: Any) -> Doc:
    return with_pins(
        {
            "schema_version": "1.0",
            "dossier_id": "case",
            "dossier_version": 1,
            "synthetic": True,
            "title": "Invented dossier",
            "domains": DOMAINS,
            "symbols": SYMBOLS,
            "statements": statements,
            "steps": [],
            "evidence": [],
            "obligations": [],
        }
        | changes
    )


def chain() -> Doc:
    """Two assumptions, a lemma, a conclusion and one unrelated conclusion."""
    return dossier(
        [
            assumption("reliable"),
            assumption("other"),
            statement("lemma", "CITED_THEOREM", citations=LINE_1, given=["reliable"]),
            statement("result", "CITED_THEOREM", given=["reliable"]),
            statement("unrelated", "CITED_THEOREM", citations=LINE_1, given=["other"]),
        ],
        steps=[step("result", "lemma")],
    )


def changed() -> Doc:
    """The same dossier after someone weakened an assumption."""
    document = chain()
    document["statements"][0]["text"] = "Invented weaker assumption"
    return document


def membership() -> Doc:
    """One claim that holds for the sets it names, and one that does not."""
    return dossier(
        [
            statement("one-more", "CHECKED_INSTANCE", over=[("FORALL", "x", "p12")],
                      evidence=["a"]),
            statement("two-more", "CONJECTURE", over=[("FORALL", "x", "p30")], evidence=["b"]),
        ],
        domains=[domain("all", "INFINITE"), domain("p12", size=12, of="all"),
                 domain("p30", size=30, of="all")],
        evidence=[
            evidence("a", enumerate_majorities("abc", "abcd"), "p12"),
            evidence("b", enumerate_majorities("abc", "abcde"), "p30"),
        ],
    )  # fmt: skip


def bounded_proof() -> Doc:
    return dossier(
        [statement("claim", "CITED_THEOREM", over=[("FORALL", "x", "all")], evidence=["e"])],
        evidence=[evidence("e", record(kind="PROOF_CHECK", exhaustive=False), "three")],
    )


def conflicting_record() -> Doc:
    witness = {"size": 1, "smallest": None, "items": ["synthetic exception"]}
    return dossier(
        [statement("claim", "CITED_THEOREM", citations=LINE_1, evidence=["e"])],
        evidence=[evidence("e", record(witness=witness))],
    )


def lean_capture() -> Doc:
    return {
        "schema_version": "1.0",
        "checker_version": "synthetic-4.1",
        "property": "Invented assertion",
        "bounds": [{"name": "members", "value": "3"}],
        "exhaustive": True,
        "outcome": "PASSED",
        "cases": 9,
        "witness": None,
        "artifact": source(PROOF_ARTIFACT, "artifact.txt") | {"source_id": "src.proof-artifact"},
    }


HEAD = "TLC2 Version 9.99 of 1 January 2000\nThis log is invented.\n{mode}\n"
COUNT = "{made} states generated, {found} distinct states found, {left} states left on queue.\n"
GOOD = "Model checking completed. No error has been found.\n"


def logs() -> dict[str, bytes]:
    head = HEAD.format(mode="Running breadth-first search Model-Checking")
    walk = HEAD.format(mode="Running Random Simulation with seed 1")
    broken = (
        "Error: Invariant Agreement is violated.\nError: The behavior up to this point is:\n"
        "State 1: <Initial predicate>\n/\\ x = 0\n\nState 2: <Vote line 1 of module M>\n/\\ x = 1\n"
    )
    done = COUNT.format(made=90, found=30, left=0)
    text = {
        "passed": head + GOOD + done,
        "stopped": head + "Progress(3): " + COUNT.format(made=90, found=30, left=7),
        "left-over": head + GOOD + COUNT.format(made=90, found=30, left=7),
        "empty": head + GOOD + COUNT.format(made=0, found=0, left=0),
        "violated": head + broken + COUNT.format(made=9, found=4, left=2),
        "walked": walk + GOOD + done,
        "failed": head + "Error: The constant N has no value.\n",
        "action-violation": head
        + broken.replace(
            "Invariant Agreement", "Action property line 12, col 9 to line 12, col 30 of module M"
        ),
        "temporal-violation": (
            head
            + broken.replace(
                "Error: Invariant Agreement is violated.\nError: The behavior up to this point is:",
                "Error: Temporal properties were violated.\n"
                "Error: The following behavior constitutes a counter-example:",
            )
            + "Back to state 1: <Initial predicate>\n"
        ),
        "timeout": head + "Error: TLC timed out.\n",
    }
    return {name: body.encode() for name, body in text.items()}


def source(data: bytes, path: str) -> Doc:
    return {
        "source_id": "src.log",
        "project": "onconsensus",
        "kind": "evidence_package",
        "repository": "onConsensus/synthetic",
        "revision": "fixture:formal-v1",
        "path": path,
        "digest": digest_bytes(data),
        "sensitivity": "public",
    }


def committed() -> dict[str, bytes]:
    files = {f"logs/{name}.out": body for name, body in logs().items()}
    files["logs/passed.source.json"] = pretty(source(logs()["passed"], "passed.out")).encode()
    files["checker.txt"] = CHECKER_OUTPUT
    files["lean/artifact.txt"] = PROOF_ARTIFACT
    capture = pretty(lean_capture()).encode()
    files["lean/report.json"] = capture
    files["lean/source.json"] = pretty(source(capture, "report.json")).encode()
    documents = {
        "chain": chain(),
        "changed-assumption": changed(),
        "membership": membership(),
        "bounded-proof": bounded_proof(),
        "conflicting-record": conflicting_record(),
    }
    for name, document in documents.items():
        files[f"{name}.json"] = pretty(document).encode()
    files["evidence.json"] = pretty(register()).encode()
    from formal.math_cases import committed as math_fixtures

    return files | math_fixtures()


if __name__ == "__main__":
    oc_testing.write_tree(oc_testing.FIXTURES / "formal", committed())
