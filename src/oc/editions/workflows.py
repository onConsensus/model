"""The website's publication workflows, explained. Nothing here can start one.

Three separate things are called publishing: releasing a research edition,
deploying the site, and tagging a publication issue. A success in one says
nothing about the others.
"""

from __future__ import annotations

import re
from typing import Any

from oc.core.canonical import digest_bytes
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.editions.reasons import EditionsReason as R
from oc.manifest.findings import Findings
from oc.manifest.records import EvidenceFiles

type Job = tuple[str, tuple[str, ...], str, str | None]

EDITORIAL = "approval in the research-editorial environment"

WORKFLOWS: tuple[tuple[str, str, str, tuple[Job, ...]], ...] = (
    (
        ".github/workflows/research-release.yml",
        "Release one version of one research edition",
        "edition/<study>/v<major>.<minor>",
        (
            ("unit_tests", (), "tests the release tools", None),
            ("assemble", (), "builds the edition bundle at the candidate commit", None),
            ("replay", ("assemble",), "replays the study from the bundle and compares", None),
            (
                "promote",
                ("unit_tests", "assemble", "replay"),
                "publishes the release; runs in release mode only",
                EDITORIAL,
            ),
        ),
    ),
    (
        ".github/workflows/deploy.yml",
        "Deploy the whole site to Pages, or roll it back",
        "Pages deployments, without a tag",
        (
            ("decide", (), "decides whether there is anything to deploy", None),
            ("build", ("decide",), "builds the site", None),
            ("verify", ("build",), "checks the built site before it is public", None),
            ("publish", ("build", "verify"), "makes the build public", None),
            ("postverify", ("build", "publish"), "checks what the public site serves", None),
            ("rollback", (), "selects an earlier build", None),
            ("rollback_publish", ("rollback",), "makes the earlier build public", None),
            (
                "rollback_postverify",
                ("rollback", "rollback_publish"),
                "checks what the public site serves after a rollback",
                None,
            ),
        ),
    ),
    (
        ".github/workflows/publication-editions.yml",
        "Tag an issue of the publication, which lists articles",
        "edition-<number>",
        (
            ("validate", (), "checks the list of issues", None),
            ("publish", ("validate",), "creates the tag and release of a new issue", None),
        ),
    ),
)

_JOB = re.compile(
    r"^  ([A-Za-z_][\w-]*):[^\S\n]*(?:#.*)?\n((?:(?:    .*|[^\S\n]*(?:#.*)?)\n)*)", re.M
)
_NEEDS = re.compile(r"^    needs:[^\S\n]*(.*(?:\n      - .*)*)", re.M)


def read_jobs(text: str) -> dict[str, tuple[str, ...]]:
    """Job names and what each needs. Only this much of the YAML is read."""
    _, found, body = f"\n{text}\n".partition("\njobs:")
    if not found:
        return {}
    jobs = {}
    for name, block in _JOB.findall(body[body.index("\n") + 1 :]):
        needs = _NEEDS.search(block)
        jobs[name] = tuple(re.findall(r"[A-Za-z_][\w-]*", needs.group(1))) if needs else ()
    return jobs


def workflow_map(files: EvidenceFiles) -> dict[str, Any]:
    """The map, with every difference from the workflow files as they are."""
    f, workflows = Findings(), []
    for path, purpose, namespace, jobs in WORKFLOWS:
        try:
            data = files.read(path)
            actual = read_jobs(data.decode("utf-8", "replace"))
            digest = digest_bytes(data)
        except OcError:
            f.unknown("workflows", R.EDITIONS_WORKFLOW_MISSING, path)
            actual, digest = {}, None
        for name in sorted(set(actual) ^ {job[0] for job in jobs}) if digest else ():
            f.fail("workflows", R.EDITIONS_WORKFLOW_CHANGED, f"{path} {name}")
        for name, needs, _, _ in jobs:
            if name in actual and set(actual[name]) != set(needs):
                f.fail("workflows", R.EDITIONS_WORKFLOW_CHANGED, f"{path} {name} needs")
        workflows.append(
            {
                "path": path,
                "purpose": purpose,
                "namespace": namespace,
                "digest": digest,
                "jobs": [
                    {
                        "name": name,
                        "needs": list(needs),
                        "does": does,
                        "human_gate": gate,
                        "present": name in actual,
                    }
                    for name, needs, does, gate in jobs
                ],
            }
        )
    f.settle("workflows")
    result = {
        "schema_version": "1.0",
        "workflows": workflows,
        "findings": f.to_list(),
        "verdict": f.verdict.value,
        "invokes": False,
    }
    validate(result, "v1/editions/workflow_map.schema.json")
    return result
