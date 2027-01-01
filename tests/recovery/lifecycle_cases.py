"""Model-only historical exports. Everything in the fixtures is invented."""

from __future__ import annotations

import copy
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path[0] = str(Path(__file__).resolve().parents[1])
import oc_testing
from oc.core.canonical import digest_bytes, pretty
from oc.recovery.register import profile_digest
from recovery.exports import export, newer, profile, resource, table
from review.ledgers import Ledger

ROOT = oc_testing.FIXTURES / "recovery/lifecycle"


def examples():
    old, new = profile(), copy.deepcopy(profile())
    new["register_version"] = "fixture-8"
    new["resources"]["roles"]["title"] = "Resource title"
    new["resources"]["columns"] = [
        "Resource title",
        *[name for name in old["resources"]["columns"] if name != "Title"],
    ]
    row = resource(
        "FIX-ML",
        Title="Artificial intelligence evaluation",
        Topic="AI",
        Notes="Invented historical notes",
    )
    past, past_tables = export([row, resource("FIX-ARCHIVE")], [])
    current_row = {"Resource title" if key == "Title" else key: value for key, value in row.items()}
    new_resources = table(new["resources"]["columns"], [current_row])
    current, tables = export([], [], register_version=new["register_version"], **newer())
    current["resources"]["digest"] = digest_bytes(new_resources)
    tables["resources"] = new_resources
    ledger = Ledger().person("fixture-custodian", "release_owner")
    for index, described in enumerate((old, new), start=1):
        ledger.decide(
            "fixture-custodian",
            "register_confirmation",
            subject_digest=profile_digest(described),
            receipt_id=f"fixture-schema-confirmation-{index}",
        )
    return old, new, past, past_tables, current, tables, ledger.document


def fixture() -> dict[str, bytes]:
    old, new, past, before, current, after, ledger = examples()
    result = {}
    for folder, batch, tables, described in (
        ("earlier", past, before, old),
        ("later", current, after, new),
    ):
        result.update(
            {f"{folder}/{name}.csv": data for name, data in tables.items()},
        )
        for name, doc in (
            ("batch.json", batch),
            ("profile.json", described),
            ("reviews.json", ledger),
        ):
            result[f"{folder}/{name}"] = pretty(doc).encode()
    return result


if __name__ == "__main__":
    oc_testing.write_tree(ROOT, fixture())
