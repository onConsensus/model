"""An index of recorded protocols, packages, results and editions.

The website owns the archive. This index is derived from it on demand and is
never a second register: delete it and nothing is lost.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

from oc.core.canonical import digest_bytes
from oc.core.errors import OcError
from oc.manifest.reasons import ManifestReason as R
from oc.manifest.records import EvidenceFiles, exact, parse_object, sha256_ref, text_or_none

EVIDENCE = "methodology/evidence"
LATEST_INDEX = "_data/experiment_evidence.json"


class RecordKind(StrEnum):
    """What a file is evidence of. One kind never stands in for another."""

    PROTOCOL = "protocol"  # what was promised before the run
    IMPLEMENTATION = "implementation"  # what was executed
    INPUT = "input"  # what the execution read
    OBSERVATION = "observation"  # what came out
    RELEASE = "release"  # what was selected or approved for readers
    OTHER = "other"


# First match wins. Paths are those of the website repository.
_KINDS: tuple[tuple[RecordKind, re.Pattern[str]], ...] = tuple(
    (kind, re.compile(pattern))
    for kind, pattern in (
        (RecordKind.INPUT, r"methodology/evidence/[^/]+/inputs/.+"),
        (RecordKind.OBSERVATION, r"methodology/(evidence|exploratory)/.+"),
        (RecordKind.OBSERVATION, r"methodology/run-[0-9]+\.json"),
        (RecordKind.OBSERVATION, r"methodology/editions/[^/]+/[^/]+/provenance/.+"),
        (RecordKind.RELEASE, r"methodology/editions/.+"),
        (RecordKind.RELEASE, r"_data/(research|publication)_editions\.json"),
        (RecordKind.PROTOCOL, r"methodology/[^/]+/protocol/v[1-9][0-9]*\.json"),
        (RecordKind.OBSERVATION, r"methodology/[^/]+/(result\.json|confirmation/.+)"),
        (RecordKind.IMPLEMENTATION, r"methodology/[^/]+/.+\.(py|go|mjs|js|rb)"),
        (RecordKind.IMPLEMENTATION, r"methodology/(.+/)?go\.(mod|sum)"),
        (RecordKind.IMPLEMENTATION, r"scripts/.+|\.github/workflows/.+"),
        (RecordKind.INPUT, r"methodology/[^/]+/.+\.(csv|tsv|json|txt)|_third_party/.+"),
    )
)


def classify(path: str) -> RecordKind:
    return next((kind for kind, rule in _KINDS if rule.fullmatch(path)), RecordKind.OTHER)


_PROTOCOL = re.compile(r"methodology/([^/]+)/protocol/v([1-9][0-9]*)\.json")
_EDITION = re.compile(r"methodology/editions/([^/]+)/v([0-9]+\.[0-9]+)/edition\.json")


def build_catalog(files: EvidenceFiles) -> dict[str, Any]:
    """Every protocol, package and edition, with results grouped by digest.

    Packages are listed from their receipts, not verified: `oc evidence verify`
    does that for one package at a time.
    """
    protocols, packages, editions, exploratory = [], [], [], set()
    results: dict[tuple[str, str], list[str]] = {}
    for path in files.below("methodology"):
        if match := _PROTOCOL.fullmatch(path):
            data = files.read(path)
            protocols.append(
                {
                    "study": match.group(1),
                    "version": int(match.group(2)),
                    "path": path,
                    "digest": digest_bytes(data),
                    "class": text_or_none(parse_object(data, path).get("class")),
                }
            )
        elif match := _EDITION.fullmatch(path):
            manifest = parse_object(files.read(path), path)
            editions.append(
                {
                    "study": match.group(1),
                    "version": match.group(2),
                    "path": path,
                    "edition_digest": sha256_ref(manifest.get("edition_digest"), path),
                }
            )
        elif path.startswith("methodology/exploratory/") and path.count("/") > 2:
            exploratory.add("/".join(path.split("/")[:3]))
        elif re.fullmatch(EVIDENCE + r"/[^/]+/receipt\.json", path):
            data = files.read(path)
            receipt, package = parse_object(data, path), path.removesuffix("/receipt.json")
            studies: dict[str, str] = {}
            for entry in receipt.get("results") or []:
                if not isinstance(entry, dict) or not isinstance(entry.get("study"), str):
                    raise OcError(R.MANIFEST_RECORD_INVALID, "a result has no study", where=path)
                digest = sha256_ref(entry.get("result_sha256"), path)
                studies[entry["study"]] = digest
                results.setdefault((entry["study"], digest), []).append(package)
            packages.append(
                {
                    "path": package,
                    "source_commit": text_or_none(receipt.get("source_commit")),
                    "run_id": text_or_none(receipt.get("run_id")),
                    "attempt": text_or_none(receipt.get("attempt")),
                    "completed_at": text_or_none(receipt.get("completed_at")),
                    "receipt_digest": digest_bytes(data),
                    "studies": studies,
                }
            )
    return {
        "schema_version": "1.0",
        "protocols": sorted(protocols, key=lambda p: (p["study"], p["version"])),
        "packages": sorted(packages, key=lambda p: p["path"]),
        "results": [
            {"study": study, "digest": digest, "packages": sorted(found)}
            for (study, digest), found in sorted(results.items())
        ],
        "editions": sorted(editions, key=lambda e: e["path"]),
        "exploratory": sorted(exploratory),
    }


def latest_package(files: EvidenceFiles, study: str) -> dict[str, Any] | None:
    """The package the website's index calls newest for a study, or None."""
    index = parse_object(files.read(LATEST_INDEX), LATEST_INDEX)
    entry = index.get(study)
    if not isinstance(entry, dict):
        return None
    return {
        "package": str(entry.get("package", "")).lstrip("/"),
        "source_commit": text_or_none(entry.get("source_commit")),
        "result_digest": sha256_ref(entry.get("result_sha256"), LATEST_INDEX),
        "run_id": text_or_none(exact(entry.get("run_id"))),
    }
