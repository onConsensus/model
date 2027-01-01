"""Builds synthetic register exports.

Every header, identifier, person and link is invented. The headers show the
fixed widths of 19 and 10. They are not the headers of the real register,
which has not been verified.

Run `python tests/recovery/exports.py` to rewrite the committed fixtures.
"""

from __future__ import annotations

import csv
import io
import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import digest_bytes, pretty
from oc.recovery.register import profile_digest
from review.ledgers import Ledger

AS_OF = "2026-01-15T12:00:00Z"

RESOURCE_COLUMNS = [
    "Fixture ID", "Other names", "Programme", "Type", "Title", "Link", "Revision", "SHA-256",
    "Statement", "Entered by", "Entered (UTC)", "State", "Corrects", "Supersedes", "Result",
    "Topic", "Priority", "Next step", "Notes",
]  # fmt: skip
EVIDENCE_COLUMNS = [
    "Evidence ID", "Fixture ID", "Programme", "Link", "SHA-256", "Result", "Entered by",
    "Entered (UTC)", "State", "Corrects",
]  # fmt: skip


def profile() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "project": "onconsensus",
        "project_names": ["onConsensus"],
        "custodian_ref": "fixture-custodian",
        "register_id": "fixture-register",
        "register_version": "fixture-7",
        "excluded_registers": ["fixture-other-register"],
        "resources": {
            "title": "Resources",
            "sheet_id": "fixture-tab-resources",
            "columns": RESOURCE_COLUMNS,
            "roles": {
                "resource_id": "Fixture ID",
                "aliases": "Other names",
                "project": "Programme",
                "kind": "Type",
                "title": "Title",
                "url": "Link",
                "source_revision": "Revision",
                "source_digest": "SHA-256",
                "claim": "Statement",
                "author": "Entered by",
                "recorded_at": "Entered (UTC)",
                "status": "State",
                "corrects": "Corrects",
                "supersedes": "Supersedes",
                "result": "Result",
                "topics": "Topic",
            },
        },
        "evidence": {
            "title": "Evidence",
            "sheet_id": "fixture-tab-evidence",
            "columns": EVIDENCE_COLUMNS,
            "roles": {
                "evidence_id": "Evidence ID",
                "resource_id": "Fixture ID",
                "project": "Programme",
                "url": "Link",
                "source_digest": "SHA-256",
                "result": "Result",
                "author": "Entered by",
                "recorded_at": "Entered (UTC)",
                "status": "State",
                "corrects": "Corrects",
            },
        },
        "evidence_id_prefix": "FIX-EV-",
        "kinds": [
            {"value": "study", "destination": "studies"},
            {"value": "lead", "destination": "research_leads"},
            {"value": "release receipt", "destination": "release_receipts"},
        ],
        "disputed_statuses": ["disputed"],
    }


def resource(name: str, **cells: str) -> dict[str, str]:
    """A complete row about its own source, unless `cells` says otherwise."""
    return {
        "Fixture ID": name,
        "Programme": "onConsensus",
        "Type": "study",
        "Title": f"Synthetic title {name}",
        "Link": f"https://example.invalid/{name}",
        "Revision": "r1",
        "Statement": f"Synthetic statement {name}",
        "Entered by": "fixture-person",
        "Entered (UTC)": "2025-11-01T09:00:00Z",
    } | {key.replace("_", " "): value for key, value in cells.items()}


def evidence(name: str, resource_id: str, **cells: str) -> dict[str, str]:
    return {
        "Evidence ID": name,
        "Fixture ID": resource_id,
        "Programme": "onConsensus",
        "Entered by": "fixture-person",
        "Entered (UTC)": "2025-11-02T09:00:00Z",
    } | {key.replace("_", " "): value for key, value in cells.items()}


def table(columns: list[str], rows: list[dict[str, str]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        if unknown := row.keys() - set(columns):
            raise ValueError(f"no such column: {unknown}")
        writer.writerow([row.get(column, "") for column in columns])
    return stream.getvalue().encode()


def export(
    resources: list[dict[str, str]], evidence_rows: list[dict[str, str]], **changes: Any
) -> tuple[dict[str, Any], dict[str, bytes]]:
    tables = {
        "resources": table(RESOURCE_COLUMNS, resources),
        "evidence": table(EVIDENCE_COLUMNS, evidence_rows),
    }
    batch = {
        "schema_version": "1.0",
        "project": "onconsensus",
        "custodian_ref": "fixture-custodian",
        "register_id": "fixture-register",
        "register_version": "fixture-7",
        "file": {
            "name": "synthetic-register",
            "revision": "fixture-revision-1",
            "digest": digest_bytes(b"synthetic register file"),
        },
        "exported_at": "2026-01-10T08:00:00Z",
        "resources": {
            "title": "Resources",
            "sheet_id": "fixture-tab-resources",
            "path": "resources.csv",
            "digest": digest_bytes(tables["resources"]),
        },
        "evidence": {
            "title": "Evidence",
            "sheet_id": "fixture-tab-evidence",
            "path": "evidence.csv",
            "digest": digest_bytes(tables["evidence"]),
        },
    }
    return batch | changes, tables


def confirmation(document: dict[str, Any]) -> Ledger:
    """An invented custodian confirms the invented profile."""
    ledger = Ledger().person("fixture-custodian", "release_owner")
    return ledger.decide(
        "fixture-custodian", "register_confirmation", subject_digest=profile_digest(document)
    )


def newer(number: int = 2) -> dict[str, Any]:
    """An independently dated synthetic capture of the same workbook."""
    revision = f"fixture-revision-{number}"
    return {
        "file": {
            "name": "synthetic-register",
            "revision": revision,
            "digest": digest_bytes(revision.encode()),
        },
        "exported_at": f"2026-01-{9 + number:02}T08:00:00Z",
    }


CLEAN = (
    [
        resource(
            "FIX-1",
            Topic="consensus, distributed systems",
            Result="Holds in simulation, see FIX-EV-1 and FIX-EV-2.",
        ),
        resource(
            "FIX-2",
            Type="lead",
            Other_names="FIX-OLD-2;FIX-LEGACY-2",
            Topic="cryptography, governance, mathematics",
        ),
        resource("FIX-3", Type="release receipt", Corrects="FIX-2"),
    ],
    [evidence("FIX-EV-1", "FIX-1"), evidence("FIX-EV-2", "FIX-1")],
)
MIXED = (
    [
        *CLEAN[0],
        resource("FIX-3", Type="release receipt", Corrects="FIX-2"),
        resource("FIX-4", Corrects="FIX-NOWHERE"),
        resource("FIX-5", State="Disputed"),
        resource("FIX-6", Programme="Another programme"),
        resource(""),
    ],
    [*CLEAN[1], evidence("FIX-EV-3", "FIX-404")],
)


def committed() -> dict[str, dict[str, bytes]]:
    described = profile()
    shared = {
        "profile.json": pretty(described).encode(),
        "reviews.json": pretty(confirmation(described).document).encode(),
    }
    found = {}
    for name, rows in (("clean", CLEAN), ("mixed", MIXED)):
        batch, tables = export(*rows)
        found[name] = {
            **shared,
            "batch.json": pretty(batch).encode(),
            "resources.csv": tables["resources"],
            "evidence.csv": tables["evidence"],
        }
    return found


if __name__ == "__main__":
    for bundle, files in committed().items():
        oc_testing.write_tree(oc_testing.FIXTURES / "recovery" / bundle, files)
