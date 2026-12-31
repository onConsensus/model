"""Invented editions of the synthetic coin study, and what was seen of them.

Builds on the archive in `tests/manifest`. Every person, run, tag and date is
made up. Run `python tests/editions/releases.py` to rewrite the committed
fixture; a test fails if it differs.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from manifest import archive
from oc.editions.trace import edition_digest

FIXTURE = oc_testing.FIXTURES / "editions"
STUDY = archive.STUDY
FOLDER = f"methodology/editions/{STUDY}"
TAG = f"edition/{STUDY}/v1.0"
RELEASED = "2026-02-01T00:00:00Z"
AS_OF = "2026-03-01T00:00:00Z"
RELEASE_COMMIT = "e" * 40
DEPLOYED = "f" * 40
ISSUE = {
    "number": 3,
    "commit": "9" * 40,
    "articles": [{"title": "Synthetic coin", "slug": STUDY}],
}
WORKFLOWS = {
    "research-release": """name: Research release
on:
  workflow_dispatch:
jobs:
  unit_tests:
    runs-on: none
  assemble:  # a comment
    runs-on: none

  # another comment
  replay:
    needs: assemble
  promote:
    needs: [unit_tests, assemble, replay]
    environment: research-editorial
""",
    "deploy": """jobs:
  decide:
    runs-on: none
  build:
    needs: decide
  verify:
    needs: build
  publish:
    needs: [build, verify]
  postverify:
    needs:
      - build
      - publish
  rollback:
    runs-on: none
  rollback_publish:
    needs: rollback
  rollback_postverify:
    needs: [rollback, rollback_publish]
permissions: {}
""",
    "publication-editions": """jobs:
  validate:
    runs-on: none
  publish:
    needs: validate
""",
}


def edition(site: archive.Site, version: str = "1.0", rehearsal: bool = False) -> dict[str, Any]:
    files, package = site.files(), site.package
    study = f"methodology/{STUDY}"
    draft, script = f"_drafts/{STUDY}.md", f"{study}/experiment.py"
    return {
        "study": STUDY,
        "version": version,
        "class": site.protocol["class"],
        "rehearsal": rehearsal,
        "supersedes": None,
        "dates": {"run_completed_at": "2026-01-10T10:01:30Z"},
        "article": {
            "slug": STUDY,
            "source_path": draft,
            "sha256": archive.sha(files[draft]),
            "claims_sha256": archive.sha(files[f"{study}/claims.json"]),
        },
        "protocol": {
            "path": f"{study}/protocol/v1.json",
            "version": 1,
            "sha256": archive.sha(files[f"{study}/protocol/v1.json"]),
            "registration": {
                "commit": archive.REGISTERED,
                "committed_at": "2026-01-05T01:00:00+01:00",
            },
        },
        "analysis": {
            "result": {
                "path": f"results/{STUDY}.json",
                "sha256": archive.sha(files[f"{package}/results/{STUDY}.json"]),
            },
            "scripts": [{"path": script, "sha256": archive.sha(files[script])}],
        },
        "source": {
            "commit": site.source,
            "package": package,
            "package_manifest_sha256": archive.sha(files[f"{package}/manifest.json"]),
        },
        "runs": [{"run_id": site.run_id}],
    }


def release(digest: str) -> dict[str, Any]:
    """A complete release section, reviewed and approved by different people."""
    bare = digest.removeprefix("sha256:")
    return {
        "tag": TAG,
        "asset": {"name": "edition.tar", "sha256": "7" * 64, "bytes": 10},
        "machine_replay": {"run_id": "9000000009", "attempt": 1, "matched": True},
        "methods_review": {
            "reviewer": "synthetic-reviewer",
            "decision": "accept",
            "edition_digest": bare,
            "at": "2026-01-20T00:00:00Z",
        },
        "editorial_approval": {
            "approver": "synthetic-editor",
            "authors": ["synthetic-author"],
            "decision": "approve",
            "edition_digest": bare,
            "at": "2026-01-25T00:00:00Z",
        },
        "published_at": RELEASED,
        "superseded_by": None,
    }


class Editions:
    """The archive with editions. Tests change `documents`, then call `files()`."""

    def __init__(
        self, rehearsal: bool = False, released: bool = False, site: archive.Site | None = None
    ) -> None:
        self.site = site or archive.Site()
        self.documents = {"1.0": self.document(edition(self.site, rehearsal=rehearsal))}
        self.status = {"1.0": "rehearsal" if rehearsal else "released" if released else "candidate"}
        if released:
            first = self.documents["1.0"]
            first["release"] = release(edition_digest(first["edition"]))
        self.extra: dict[str, bytes] = {}

    @staticmethod
    def document(body: dict[str, Any]) -> dict[str, Any]:
        digest = edition_digest(body).removeprefix("sha256:")
        return {"schema_version": 1, "edition": body, "edition_digest": digest, "release": None}

    def supersede(self, kind: str, published_at: str | None = "2026-02-10T00:00:00Z") -> None:
        """Add version 1.1, which corrects or withdraws version 1.0."""
        first = self.documents["1.0"]
        body = edition(self.site, "1.1")
        body["supersedes"] = {
            "version": "1.0",
            "edition_digest": first["edition_digest"],
            "kind": kind,
            "notice": "invented",
        }
        second = self.document(body)
        digest = edition_digest(body)
        second["release"] = release(digest) | {
            "tag": f"edition/{STUDY}/v1.1",
            "published_at": published_at,
        }
        first["release"]["superseded_by"] = {
            "version": "1.1",
            "edition_digest": digest.removeprefix("sha256:"),
        }
        self.documents["1.1"] = second
        self.status = {
            "1.0": "withdrawn" if kind == "withdrawal" else "superseded",
            "1.1": "released",
        }

    def files(self) -> dict[str, bytes]:
        index = {
            STUDY: {
                "versions": {
                    version: {
                        "edition_digest": document["edition_digest"],
                        "status": self.status[version],
                    }
                    for version, document in self.documents.items()
                }
            }
        }
        record = archive.run_record()
        return {
            **self.site.files(),
            **{
                f"{FOLDER}/v{version}/edition.json": archive.pretty(document)
                for version, document in self.documents.items()
            },
            **{
                f"{FOLDER}/v{version}/provenance/runs/{archive.RUN_ID}.json": record
                for version in self.documents
            },
            **{f".github/workflows/{name}.yml": t.encode() for name, t in WORKFLOWS.items()},
            "_data/research_editions.json": archive.pretty(index),
            "_data/publication_editions.json": archive.pretty([ISSUE]),
            **self.extra,
        }


def observed(files: dict[str, bytes]) -> dict[str, Any]:
    """The release was tagged, the site deployed and checked, and the manifest served."""
    path = f"{FOLDER}/v1.0/edition.json"
    return {
        "schema_version": "1.0",
        "tags": [
            {"name": TAG, "commit": RELEASE_COMMIT, "observed_at": "2026-02-02T00:00:00Z"},
            {"name": "edition-3", "commit": "9" * 40, "observed_at": "2026-02-02T00:00:00Z"},
        ],
        "releases": [
            {
                "tag": TAG,
                "draft": False,
                "published_at": RELEASED,
                "asset_digests": ["sha256:" + "7" * 64],
                "observed_at": "2026-02-02T00:00:00Z",
            }
        ],
        "deployments": [deployment("9000000020", "2026-02-01T01:00:00Z")],
        "served": [
            {
                "path": path,
                "commit": DEPLOYED,
                "digest": "sha256:" + archive.sha(files[path]),
                "observed_at": "2026-02-02T00:00:00Z",
            }
        ],
    }


def deployment(
    run_id: str, at: str, publish: str = "success", postverify: str = "success"
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "commit": DEPLOYED,
        "kind": "deploy",
        "publish": publish,
        "postverify": postverify,
        "finished_at": at,
    }


def decision(digest: str, kind: str = "scientific_review") -> dict[str, Any]:
    return {
        "receipt_digest": "sha256:" + "5" * 64,
        "subject_digest": digest,
        "decision_type": kind,
        "role": "scientific_reviewer",
        "identity_ref": "synthetic-reviewer",
        "decided_at": "2026-01-20T00:00:00Z",
        "expires": None,
    }


def fixture() -> dict[str, bytes]:
    """A rehearsal, as committed evidence for the most important case."""
    editions = Editions(rehearsal=True)
    files = editions.files()
    seen = observed(files)
    seen["tags"], seen["releases"] = seen["tags"][1:], []
    return {
        **{f"root/{name}": data for name, data in files.items()},
        "observations.json": archive.pretty(seen),
    }


if __name__ == "__main__":
    oc_testing.write_tree(FIXTURE, fixture())
    print(json.dumps({"files": len(fixture())}))
