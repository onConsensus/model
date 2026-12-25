"""An invented literature on invented protocols, and 20 questions about it.

The right answers were written before the first run and are not adjusted to it.
Run `python tests/literature/corpus.py` to rewrite the fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from bibliography.responses import arxiv, crossref, held
from oc.core.canonical import digest_bytes, pretty

FOLDER = oc_testing.FIXTURES / "literature"
AS_OF = "2026-03-01T00:00:00Z"
SEEN = "2026-02-01T00:00:00Z"


def doi(name: str) -> str:
    return f"doi:10.5555/lit.{name}"


# name: (title, year, held copy, other Crossref fields)
WORKS: dict[str, tuple[str, int, bool, dict[str, Any]]] = {
    "tide": ("Tidewheel: View Changes Without Locks", 2022, True, {}),
    "fast": ("Tidewheel-F: Fast View Changes", 2023, True, {}),
    "fast.err": ("Erratum: Fast View Changes", 2024, True, {
        "update-to": [{"DOI": "10.5555/lit.fast", "type": "erratum"}]}),
    "harbour": ("A Field Report From Harbour Nodes", 2025, True, {"abstract": None}),
    "production": ("Tidewheel in Production", 2024, False, {"abstract": None}),
    "lease": ("Local Reads With Leases", 2020, True, {}),
    "drift": ("When Clocks Drift", 2021, True, {}),
    "sign": ("Threshold Signatures for Large Committees", 2021, True, {}),
    "batch": ("Batching Agreement", 2019, True, {}),
    "wait": ("The Price of Waiting", 2020, True, {}),
    "cross": ("Quorum Intersection, Machine Checked", 2023, True, {}),
    "sealed": ("Sealed Notes on Tidewheel", 2025, True, {}),
}  # fmt: skip

# note: (work, kind, text, section)
NOTES: dict[str, tuple[str, str, str, str]] = {
    "tide-method": ("tide", "method", "Measured on four servers in one data centre.", "5"),
    "tide-assume": ("tide", "assumption", "Byzantine faults and partial synchrony.", "2"),
    "tide-result": ("tide", "result", "Tidewheel lowers view change latency.", "6.1"),
    "tide-limit": ("tide", "limitation", "Recovery after a restart was not measured.", "7"),
    "early-result": ("early", "result", "Tidewheel keeps view change latency unchanged.", "4"),
    "fast-assume": ("fast", "assumption", "Crash faults and partial synchrony.", "2"),
    "fast-result": ("fast", "result", "Tidewheel-F halves view change latency.", "5"),
    "err-result": ("fast.err", "result", "The corrected table shows no latency gain for "
                   "Tidewheel-F.", "1"),
    "harbour-method": ("harbour", "method", "Repeated the published setup on 100 servers.", "2"),
    "harbour-result": ("harbour", "result", "The latency gain of Tidewheel disappears in large "
                       "groups.", "3"),
    "lease-assume": ("lease", "assumption", "Synchrony: clock error stays below a bound.", "2"),
    "lease-result": ("lease", "result", "Read leases keep linearizability without a round trip.",
                     "4"),
    "drift-assume": ("drift", "assumption", "Asynchrony: clocks may drift without a bound.", "1"),
    "drift-result": ("drift", "result", "Read leases lose linearizability when clocks drift.",
                     "3"),
    "sign-result": ("sign", "result", "Threshold signatures keep throughput stable in large "
                    "groups.", "5"),
    "sign-limit": ("sign", "limitation", "Key generation is assumed and not measured.", "8"),
    "batch-result": ("batch", "result", "Batching raises throughput.", "4"),
    "wait-result": ("wait", "result", "Batching raises latency when load is low.", "3"),
    "cross-result": ("cross", "result", "Quorum intersection implies agreement under crash "
                     "faults.", "2"),
    "sealed-result": ("sealed", "result", "SECRET: Tidewheel loses liveness.", "9"),
}  # fmt: skip

STANCES = [
    ("harbour-result", "does_not_replicate", "tide-result", "human"),
    ("err-result", "opposes", "fast-result", "human"),
    ("drift-result", "opposes", "lease-result", "human"),
    ("wait-result", "limits", "batch-result", "human"),
    ("sealed-result", "opposes", "tide-result", "human"),
    ("sign-result", "supports", "cross-result", "machine"),
]

TERMS: list[tuple[str, str, list[str], list[str]]] = [
    ("mechanism", "tidewheel", ["Tidewheel", "Tide wheel"], []),
    ("mechanism", "tidewheel-f", ["Tidewheel-F", "fast Tidewheel"], []),
    ("mechanism", "read-leases", ["read leases", "read lease", "lease reads", "leases"], []),
    ("mechanism", "threshold-signatures", ["threshold signatures", "threshold signature"], []),
    ("mechanism", "batching", ["batching", "batched proposals"], []),
    ("mechanism", "quorum-intersection", ["quorum intersection", "overlapping quorums"], []),
    ("population", "small-groups", ["four servers", "small groups", "small clusters"], []),
    ("population", "large-groups", ["100 servers", "large groups", "large committees"], []),
    ("assumption", "synchrony", ["synchrony", "synchronous"], ["asynchrony"]),
    ("assumption", "asynchrony", ["asynchrony", "asynchronous", "unbounded clock drift"], []),
    ("assumption", "partial-synchrony", ["partial synchrony", "partially synchronous"], []),
    ("assumption", "crash-faults", ["crash faults", "crash failures"], ["byzantine-faults"]),
    ("assumption", "byzantine-faults", ["Byzantine faults", "Byzantine failures"], []),
    ("outcome", "latency", ["latency", "delay"], []),
    ("outcome", "throughput", ["throughput"], []),
    ("outcome", "linearizability", ["linearizability", "linearizable", "stale reads"], []),
    ("outcome", "agreement", ["agreement", "safety"], []),
    ("outcome", "liveness", ["liveness", "progress"], []),
    ("outcome", "recovery", ["recovery"], []),
]

# text, relevant works, relevant results, opposing notes that must appear
QUESTIONS: list[tuple[str, list[str], list[str], list[str]]] = [
    ("Does Tidewheel lower latency?", ["tide", "harbour", "production"],
     ["tide-result", "early-result", "harbour-result"], ["harbour-result"]),
    ("Does Tidewheel-F lower latency?", ["fast", "fast.err"], ["fast-result", "err-result"],
     ["err-result"]),
    ("What does 10.5555/LIT.TIDE report?", ["tide"], ["tide-result", "early-result"],
     ["harbour-result"]),
    ("What does https://doi.org/10.5555/lit.fast report?", ["fast"], ["fast-result"],
     ["err-result"]),
    ("Is arXiv:9912.00010v1 still right?", ["tide"], ["tide-result", "early-result"],
     ["harbour-result"]),
    ("Do read leases keep linearizability?", ["lease", "drift"],
     ["lease-result", "drift-result"], ["drift-result"]),
    ("Can lease reads return stale reads under asynchrony?", ["lease", "drift"],
     ["lease-result", "drift-result"], ["drift-result"]),
    ("Are leases safe with synchronous clocks?", ["lease", "drift"],
     ["lease-result", "drift-result"], ["drift-result"]),
    ("Do threshold signatures raise throughput in large committees?", ["sign"], ["sign-result"],
     []),
    ("How does batching change throughput?", ["batch", "wait"], ["batch-result", "wait-result"],
     ["wait-result"]),
    ("Does batching increase delay?", ["wait", "batch"], ["wait-result", "batch-result"],
     ["wait-result"]),
    ("Do overlapping quorums guarantee agreement?", ["cross"], ["cross-result"], []),
    ("Which protocols tolerate Byzantine faults?", ["tide"], ["tide-result", "early-result"], []),
    ("What was measured on 100 servers?", ["harbour", "sign"], ["harbour-result", "sign-result"],
     []),
    ("What happens when clocks drift?", ["drift"], ["drift-result"], ["drift-result"]),
    ("What did the harbour nodes report?", ["harbour"], ["harbour-result"], ["harbour-result"]),
    ("Tidewheel latency as of 2023", ["tide"], ["tide-result", "early-result"],
     ["harbour-result"]),
    ("Which paper covers sharding?", [], [], []),
    ("Which consensus design should I buy?", [], [], []),
    ("Does Tidewheel need a trusted leader to make progress?", ["tide"], [], []),
]  # fmt: skip

RESTRICTED = "sealed"


def source(name: str) -> dict[str, str]:
    return held(name.replace(".", "-"), f"synthetic copy of {name}".encode())


def files() -> dict[str, bytes]:
    result, captures, holdings = {}, [], []
    responses = {
        name: ("crossref", f"{name}.json", crossref(
            doi(name).removeprefix("doi:"), title, issued={"date-parts": [[year]]}, **extra))
        for name, (title, year, _, extra) in WORKS.items()
    }  # fmt: skip
    early = arxiv("9912.00010", 1, "Tidewheel: An Early Report",
                  "<arxiv:doi>10.5555/lit.tide</arxiv:doi>")  # fmt: skip
    responses["early"] = ("arxiv", "early.xml", early.replace(b"2025-01-01", b"2021-01-01"))
    for name, (provider, path, data) in responses.items():
        result[path] = data
        captures.append({"provider": provider, "path": path, "digest": digest_bytes(data),
                         "retrieved_at": SEEN})  # fmt: skip
        if name == "early" or WORKS[name][2]:
            holdings.append({"version": version(name), "url": f"https://library.example/{name}",
                             "retrieved_at": SEEN, "source": source(name)})  # fmt: skip
    documents: dict[str, Any] = {
        "captures": {"captures": captures, "venue_aliases": [], "holdings": holdings},
        "notes": {"notes": [
            {"note_id": name, "version": version(work), "kind": kind, "text": text,
             "basis": "STATED", "origin": "human", "author": "fixture-editor", "targets": [],
             "digest": source(work)["digest"],
             "places": [{"kind": "section", "first": section, "last": section}]}
            for name, (work, kind, text, section) in NOTES.items()]},
        "stances": {"stances": [
            {"note_id": a, "stance": s, "target": b, "origin": o, "author": "fixture-editor"}
            for a, s, b, o in STANCES]},
        "lexicon": {"terms": [{"facet": f, "term": t, "names": n, "excludes": x}
                              for f, t, n, x in TERMS]},
        "questions": {"questions": [
            {"question_id": f"q{i:02d}", "text": text, "works": [doi(w) for w in works],
             "notes": notes, "opposing": opposing}
            for i, (text, works, notes, opposing) in enumerate(QUESTIONS, 1)]},
        "policy": {"project": "onconsensus", "rules": [
            {"source_id": h["source"]["source_id"], "action": "retrieve_local",
             "result": "DENY" if h["source"]["source_id"] == RESTRICTED else "ALLOW",
             "expires": "2027-01-01T00:00:00Z"} for h in holdings]},
    }  # fmt: skip
    for name, body in documents.items():
        result[f"{name}.json"] = pretty({"schema_version": "1.0", **body}).encode()
    return result


def version(name: str) -> str:
    return "arxiv:9912.00010v1" if name == "early" else doi(name)


if __name__ == "__main__":
    oc_testing.write_tree(FOLDER, files())
