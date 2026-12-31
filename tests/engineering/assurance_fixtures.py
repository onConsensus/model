"""Public synthetic CA import failure and fixed benchmark labels."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engineering.bundles import CASES, WORKFLOW, Failure, workflow
from oc.core.canonical import pretty
from oc_testing import FIXTURES, write_tree

ROOT = FIXTURES / "engineering"
IMPORT = Failure(
    family="PYTHON_IMPORT",
    tree={
        "provider.py": 'COUNT = ("known",)\n',
        "consumer.py": "from provider import FLAG\n",
        "tests/test_import.py": "import consumer\n",
        WORKFLOW: workflow("python tests/test_import.py"),
    },
    log=[
        "Could not locate the included file 'unused.html'",
        "ImportError: cannot import name 'FLAG' from 'provider' (provider.py)",
    ],
    changed={"consumer.py": [1, 1], "provider.py": [1, 1]},
    cause=("consumer.py", 1),
    repair={"provider.py": 'COUNT = ("known",)\nFLAG = True\n'},
)


def files() -> dict[str, bytes]:
    labels = [
        {
            "bundle": key,
            "expected_path": fixture.cause[0],
            "expected_start": fixture.cause[1],
            "expected_verdict": "SUPPORTED",
        }
        for key, fixture in sorted((CASES | {"python-import": IMPORT}).items())
    ]
    labels.extend(
        {
            "bundle": name,
            "expected_path": CASES["include"].cause[0],
            "expected_start": CASES["include"].cause[1],
            "expected_verdict": verdict,
        }
        for name, verdict in (("stale", "STALE"), ("unsupported", "UNSUPPORTED"))
    )
    plan: dict[str, Any] = {
        "schema_version": "1.0",
        "cases": sorted(labels, key=lambda x: x["bundle"]),
    }
    return {f"python-import/tree/{name}": value.encode() for name, value in IMPORT.tree.items()} | {
        "python-import/record.json": pretty(IMPORT.document("python-import")).encode(),
        "benchmark.json": pretty(plan).encode(),
    }


if __name__ == "__main__":
    write_tree(ROOT, files())
