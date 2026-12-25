"""An invented miniature of the website's evidence archive.

One study tosses a simulated coin eight times. Every name, commit, run and
number is made up. Run `python tests/manifest/archive.py` to rewrite the committed
fixture; a test fails if it differs. Other areas build on `Site`.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing

STUDY = "experiment-synthetic-coin"
SOURCE = "a" * 40  # the commit the package was built from
REGISTERED = "b" * 40  # the earlier commit that registered the protocol
RUN_ID = "9000000001"
FIXTURE = oc_testing.FIXTURES / "manifest" / "site"
PACKAGE = f"methodology/evidence/{SOURCE}"
RECORD = f"methodology/editions/{STUDY}/v1.0/provenance/runs/{RUN_ID}.json"
LEDGER = f"methodology/{STUDY}/confirmation/{RUN_ID}/ledger.jsonl"
MODULE_ZIP = "_third_party/go-modules/example.invalid/dice/@v/v1.0.0.zip"

EXPERIMENT = b"""# Synthetic fixture. It is never executed.
raise SystemExit("fixture only")
"""
ARTICLE = f"""---
title: Synthetic coin
slug: {STUDY}
date: 2026-01-20
tags: [experiments]
---
Invented fixture text. The coin landed heads 5 times out of 8.
""".encode()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pretty(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()


def protocol() -> dict[str, Any]:
    csv = f"methodology/{STUDY}/tosses.csv"
    return {
        "schema_version": 1,
        "study": STUDY,
        "version": 1,
        "status": "registered",
        "class": "confirmatory",
        "data_exposure": "unseen",
        "supersedes": None,
        "replicates": None,
        "inclusion": {
            "kind": "exhaustive_grid",
            "grid": {"toss": {"from": 1, "to": 8, "step": 1}},
            "planned_cases": 8,
            "case_id": "t{toss}",
        },
        "seed_derivation": {
            "rule": "SHA-256 of the registering commit and the toss number",
            "depends_on": ["the registering commit"],
            "shared_within_pair": False,
        },
        "precision": {"kind": "exact"},
        "software": {
            "command": f"python3 scripts/run_experiments.py --study {STUDY}",
            "runtimes": {"python": "3.12.12", "go": "1.27.4"},
            "modules": [],
        },
        "inputs": [
            {
                "path": csv,
                "sha256": sha(tosses()),
                "license": "CC0-1.0",
                "redistributable": True,
            },
            {
                "path": MODULE_ZIP,
                "sha256": sha(module_zip()),
                "license": "MIT",
                "redistributable": True,
            },
        ],
        "compute_ceiling": {
            "runner": "ubuntu-24.04",
            "shards": 2,
            "minutes_per_shard": 5,
            "max_parallel": 1,
            "compressed_mib": 1,
        },
    }


def tosses() -> bytes:
    return b"toss,face\n1,H\n2,T\n3,H\n4,H\n5,T\n6,H\n7,T\n8,H\n"


def module_zip() -> bytes:
    return b"not a real archive; fixture bytes only\n"


def result() -> dict[str, Any]:
    return {
        "checks": {"every_toss_counted": True, "biased_coin_is_detected": True},
        "heads": 5,
        "tosses": 8,
        "share": 0.625,
        "seed_commit": REGISTERED,
    }


def ledger_rows() -> list[dict[str, Any]]:
    return [
        {
            "case_id": f"t{toss}",
            "pair_id": None,
            "shard": toss % 2,
            "run_id": RUN_ID,
            "attempt": 1,
            "status": "completed",
            "seed": 2**63 + toss,  # beyond what canonical JSON can hold as a number
            "params_sha256": sha(f"toss {toss}".encode()),
            "output_sha256": sha(f"output {toss}".encode()),
            "exclusion": None,
            "failure": None,
            "variable": {},
        }
        for toss in range(1, 9)
    ]


def jsonl(rows: list[dict[str, Any]]) -> bytes:
    return "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows).encode()


def attempt(number: int = 1, conclusion: str = "success") -> dict[str, Any]:
    return {
        "id": int(RUN_ID),
        "run_attempt": number,
        "event": "push",
        "conclusion": conclusion,
        "head_sha": SOURCE,
        "actor": {"login": "synthetic-operator"},
        "run_started_at": f"2026-01-10T10:0{number}:00Z",
        "updated_at": f"2026-01-10T10:0{number}:30Z",
    }


def run_record(*attempts: dict[str, Any]) -> bytes:
    found = attempts or (attempt(),)
    return pretty(
        {
            "schema_version": 1,
            "repository": "example/synthetic",
            "run_id": RUN_ID,
            "attempts": {str(item["run_attempt"]): item for item in found},
            "jobs": {},
            "artifacts": [],
            "approvals": [],
        }
    )


class Site:
    """Files of the synthetic archive. Tests change a member and call `files()`."""

    def __init__(self) -> None:
        self.protocol = protocol()
        self.result = result()
        self.article = ARTICLE
        self.runtimes = {"python": "3.12.12", "go": "go version go1.27.4 linux/amd64"}
        self.source = SOURCE
        self.run_id = RUN_ID
        self.extra_inputs: dict[str, bytes] = {}
        self.receipt_changes: dict[str, Any] = {}

    @property
    def package(self) -> str:
        return f"methodology/evidence/{self.source}"

    def study_files(self) -> dict[str, bytes]:
        folder = f"methodology/{STUDY}"
        return {
            f"{folder}/experiment.py": EXPERIMENT,
            f"{folder}/go.mod": b"module example.invalid/coin\n",
            f"{folder}/go.sum": b"example.invalid/dice v1.0.0 h1:synthetic=\n",
            f"{folder}/tosses.csv": tosses(),
            f"{folder}/claims.json": pretty(
                {
                    "study": STUDY,
                    "article_slug": STUDY,
                    "status": "bound",
                    "primary": ["heads"],
                    "claims": {"heads": {"field": "heads", "denominator": "tosses"}},
                }
            ),
            f"{folder}/protocol/v1.json": pretty(self.protocol),
            f"_drafts/{STUDY}.md": self.article,
            "scripts/run_experiments.py": EXPERIMENT,
            **self.extra_inputs,
        }

    def package_files(self) -> dict[str, bytes]:
        inputs, raw = self.study_files(), pretty(self.result)
        receipt = {
            "schema_version": 2,
            "source_commit": self.source,
            "source_modified": False,
            "runtimes": self.runtimes,
            "platform": "Linux-synthetic",
            "machine": "x86_64",
            "runner_image": {"os": "ubuntu24", "version": "20260101.1"},
            "workflow_sha": self.source,
            "workflow_sha256": sha(b"workflow"),
            "event": "push",
            "run_id": self.run_id,
            "attempt": "1",
            "started_at": "2026-01-10T10:01:05Z",
            "completed_at": "2026-01-10T10:01:25Z",
            "actor": "synthetic-operator",
            "inputs": {name: sha(data) for name, data in inputs.items()},
            "go_dependencies": {
                f"methodology/{STUDY}": {
                    "go_version": "go1.27.4",
                    "modules": [
                        {
                            "path": "example.invalid/dice",
                            "version": "v1.0.0",
                            "sum": "h1:synthetic=",
                        },
                        {"path": "example.invalid/coin", "version": "", "sum": ""},
                    ],
                }
            },
            "results": [
                {
                    "study": STUDY,
                    "result_sha256": sha(raw),
                    "script_sha256": sha(EXPERIMENT),
                    "controls": self.result["checks"],
                    "verified_article_values": [
                        {"claim": "heads", "field": "heads", "expected": "5 of 8"}
                    ],
                }
            ],
            "replay": "python3 scripts/run_experiments.py",
        } | self.receipt_changes
        members = {f"inputs/{name}": data for name, data in inputs.items()}
        members |= {f"results/{STUDY}.json": raw, "receipt.json": pretty(receipt)}
        manifest = {
            "schema_version": 1,
            "source_commit": self.source,
            "files": {n: {"bytes": len(d), "sha256": sha(d)} for n, d in members.items()},
        }
        members["manifest.json"] = pretty(manifest)
        return {f"{self.package}/{name}": data for name, data in members.items()}

    def files(self) -> dict[str, bytes]:
        licences = {
            "modules": [
                {
                    "module": "example.invalid/dice",
                    "confirmed_by": None,
                    "files": {"zip": {"path": MODULE_ZIP.split("go-modules/")[1]}},
                }
            ]
        }
        index = {
            STUDY: {
                "package": f"/{self.package}",
                "source_commit": self.source,
                "result_sha256": sha(pretty(self.result)),
                "run_id": self.run_id,
            }
        }
        return {
            **self.study_files(),
            **self.package_files(),
            RECORD: run_record(),
            LEDGER: jsonl(ledger_rows()),
            MODULE_ZIP: module_zip(),
            "_third_party/licenses.json": pretty(licences),
            "_data/experiment_evidence.json": pretty(index),
        }


def environment() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "tools": {"git": "2.43.0", "python": "3.12.12", "go": "go1.27.4"},
        "staged_modules": [
            {"path": "example.invalid/dice", "version": "v1.0.0", "sum": "h1:synthetic="}
        ],
        "available_bytes": 1_000_000,
        "network": "none",
    }


def policy(denied: str | None = None) -> dict[str, Any]:
    from oc.manifest.manifest import source_id

    return {
        "schema_version": "1.0",
        "project": "onconsensus",
        "rules": [
            {
                "source_id": source_id(item["path"]),
                "action": "retrieve_local",
                "result": "DENY" if item["path"] == denied else "ALLOW",
                "expires": "2027-01-01T00:00:00Z",
            }
            for item in protocol()["inputs"]
        ],
    }


def fixture() -> dict[str, bytes]:
    return {
        **{f"root/{name}": data for name, data in Site().files().items()},
        "environment.json": pretty(environment()),
        "policy.json": pretty(policy()),
    }


if __name__ == "__main__":
    import shutil

    shutil.rmtree(FIXTURE, ignore_errors=True)
    oc_testing.write_tree(FIXTURE, fixture())
