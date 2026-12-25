"""Trace one research edition through everything it rests on.

The website decides what an edition is. This module reads its records, checks
that they agree, and says what is missing. It never changes a status.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import Outcome, parse_time
from oc.core.errors import OcError
from oc.core.interfaces import ReviewRegistry
from oc.core.schema import validate
from oc.editions.reasons import EditionsReason as R
from oc.manifest.catalog import build_catalog
from oc.manifest.findings import Findings
from oc.manifest.package import Package, read_package
from oc.manifest.records import EvidenceFiles, parse_object, parse_record, sha256_ref, text_or_none

EDITIONS = "methodology/editions"
INDEX = "_data/research_editions.json"
ISSUES = "_data/publication_editions.json"
LABELS = ("rehearsal", "candidate", "reviewed", "released", "superseded", "withdrawn", "live")
OBSERVATIONS = "v1/editions/observations.schema.json"
REVIEW = "scientific_review"
_NOTHING_SEEN: dict[str, Any] = {
    "schema_version": "1.0",
    "tags": [],
    "releases": [],
    "deployments": [],
    "served": [],
}


def edition_digest(edition: Any) -> str:
    """The website's own digest of an edition section."""
    text = json.dumps(edition, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def utc(value: Any) -> str | None:
    """An RFC 3339 time as UTC with whole seconds, so that times can be compared."""
    if value is None:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
        if moment.tzinfo is None:
            raise ValueError("no offset")
    except ValueError:
        raise OcError(R.EDITIONS_RECORD_INVALID, "not a time with an offset") from None
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _digest_of(files: EvidenceFiles, path: str) -> str | None:
    try:
        return digest_bytes(files.read(path))
    except OcError:
        return None


def _manifests(files: EvidenceFiles, study: str) -> dict[str, dict[str, Any]]:
    """Every edition of the study, by digest."""
    found = {}
    for path in files.below(f"{EDITIONS}/{study}"):
        if path.endswith("/edition.json"):
            data = files.read(path)
            document = parse_object(data, path)
            # Digests cover the original numbers, so they need the plain reading.
            found[edition_digest(json.loads(data)["edition"])] = document
    return found


def _status(
    document: Mapping[str, Any], editions: Mapping[str, Mapping[str, Any]], as_of: str, f: Findings
) -> str:
    """The website's `status_of` convention, at a point in time."""
    edition, release = document["edition"], document["release"]
    if edition["rehearsal"]:
        if release is not None:
            f.fail("release", R.EDITIONS_REHEARSAL_RELEASED, "release")
        return "rehearsal"
    published = utc(release["published_at"]) if release else None
    if release is None or published is None or published > as_of:
        return "candidate"
    successor = release["superseded_by"]
    if successor is None:
        return "released"
    newer = editions.get(sha256_ref(successor["edition_digest"], "superseded_by"))
    if newer is None or newer["release"] is None:
        f.unknown("release", R.EDITIONS_SUCCESSOR_UNKNOWN, str(successor["version"]))
        return "superseded"
    replaced = utc(newer["release"]["published_at"])
    if replaced is None or replaced > as_of:
        return "released"
    kind = (newer["edition"]["supersedes"] or {}).get("kind")
    return "withdrawn" if kind == "withdrawal" else "superseded"


def _article(
    files: EvidenceFiles, edition: Mapping[str, Any], package: Package, f: Findings
) -> dict[str, Any]:
    article, study = edition["article"], edition["study"]
    path, recorded = article["source_path"], sha256_ref(article["sha256"], "article")
    current = _digest_of(files, path)
    if current is None:  # a draft moves when its article is published
        posts = [
            name
            for name in files.below("_posts")
            if name.endswith(f"-{article['slug']}.md") and name.count("/") == 1
        ]
        current = _digest_of(files, posts[0]) if len(posts) == 1 else None
    if current != recorded:
        f.fail("article-current", R.EDITIONS_STALE, path)
    claims = f"methodology/{study}/claims.json"
    if _digest_of(files, claims) != sha256_ref(article["claims_sha256"], "claims"):
        f.fail("article-current", R.EDITIONS_STALE, claims)
    in_package = package.files.get(f"inputs/{path}")
    if in_package is None or in_package.digest != recorded:
        f.unknown("article-at-run", R.EDITIONS_REVISED_AFTER_RUN, path, required=False)
    f.settle("article-current")
    return {
        "slug": text_or_none(article["slug"]),
        "path": path,
        "digest": recorded,
        "current_digest": current,
        "current": current == recorded,
    }


def _evidence(
    files: EvidenceFiles, edition: Mapping[str, Any], f: Findings
) -> tuple[Package, dict[str, Any], dict[str, Any]]:
    study, source = edition["study"], edition["source"]
    package = read_package(files, source["package"])
    if package.findings.verdict is not Outcome.PASS:
        f.fail("package", R.EDITIONS_PACKAGE_MISMATCH, "integrity")
    if package.manifest_digest != sha256_ref(source["package_manifest_sha256"], "source"):
        f.fail("package", R.EDITIONS_PACKAGE_MISMATCH, "manifest.json")
    if package.source_commit != source["commit"]:
        f.fail("package", R.EDITIONS_PACKAGE_MISMATCH, "source_commit")
    result = edition["analysis"]["result"]
    digest, held = sha256_ref(result["sha256"], "result"), package.files.get(result["path"])
    if held is None or held.digest != digest or result["path"] != f"results/{study}.json":
        f.fail("package", R.EDITIONS_PACKAGE_MISMATCH, result["path"])
    for script in edition["analysis"]["scripts"]:
        copy = package.files.get(f"inputs/{script['path']}")
        if copy is None or copy.digest != sha256_ref(script["sha256"], script["path"]):
            f.fail("package", R.EDITIONS_PACKAGE_MISMATCH, script["path"])

    protocol, registration = edition["protocol"], edition["protocol"]["registration"]
    registered = sha256_ref(protocol["sha256"], "protocol")
    copy = package.files.get(f"inputs/{protocol['path']}")
    if _digest_of(files, protocol["path"]) != registered:
        f.fail("protocol", R.EDITIONS_PROTOCOL_CHANGED, protocol["path"])
    if copy is None or copy.digest != registered:
        f.fail("protocol", R.EDITIONS_PROTOCOL_CHANGED, "package")
    f.settle("package")
    f.settle("protocol")
    return (
        package,
        {
            "path": protocol["path"],
            "version": protocol["version"],
            "digest": registered,
            "registration_commit": registration["commit"],
            "registered_at": utc(registration["committed_at"]),
        },
        {"path": result["path"], "digest": digest},
    )


def _lineage(
    files: EvidenceFiles, edition: Mapping[str, Any], result: str, as_of: str, f: Findings
) -> dict[str, Any]:
    """The edition's package beside the newest one that existed at `as_of`."""
    study, chosen = edition["study"], edition["source"]["package"]
    rows = [
        {
            "package": package["path"],
            "source_commit": package["source_commit"],
            "run_id": package["run_id"],
            "completed_at": utc(package["completed_at"]),
            "result_digest": package["studies"][study],
        }
        for package in build_catalog(files)["packages"]
        if study in package["studies"]
    ]
    undated = [row for row in rows if row["completed_at"] is None]
    then = [row for row in rows if row["completed_at"] is not None and row["completed_at"] <= as_of]
    own = next((row for row in rows if row["package"] == chosen), None)
    newest = max(then, key=lambda row: (row["completed_at"], row["package"]), default=None)
    same = newest is not None and newest["package"] == chosen
    if newest is not None and not same:
        f.unknown("lineage", R.EDITIONS_NEWER_EVIDENCE, newest["package"], required=False)
    if undated:
        count = f"{len(undated)} packages"
        f.unknown("lineage", R.EDITIONS_PACKAGE_UNDATED, count, required=False)
    return {
        "edition": own,
        "newest": newest,
        "same_package": same,
        "same_result": newest is not None and newest["result_digest"] == result,
        "packages_with_same_result": sum(row["result_digest"] == result for row in then),
        "undated_with_same_result": sum(row["result_digest"] == result for row in undated),
    }


def _approvals(
    release: Mapping[str, Any] | None,
    digest: str,
    registry: ReviewRegistry | None,
    as_of: str,
    f: Findings,
) -> list[dict[str, Any]]:
    """Approvals with the exact digest each one names. People are not named."""
    found = []
    for kind, accepted in (
        ("methods_review", ("accept", "accept_with_limits")),
        ("editorial_approval", ("approve",)),
    ):
        entry = release[kind] if release else None
        if entry is None or str(utc(entry["at"])) > as_of:
            continue
        named = sha256_ref(entry["edition_digest"], kind)
        independent = entry.get("independent", True)
        if kind == "editorial_approval" and entry["approver"] in entry["authors"]:
            independent = False
        if named != digest:
            f.fail("approvals", R.EDITIONS_APPROVAL_OTHER_DIGEST, kind)
        if entry["decision"] not in accepted:
            f.fail("approvals", R.EDITIONS_APPROVAL_REJECTED, kind)
        if not independent:
            f.unknown("approvals", R.EDITIONS_APPROVAL_NOT_INDEPENDENT, kind, required=False)
        found.append(
            {
                "kind": kind,
                "source": "release_section",
                "authorizes": named,
                "applies": named == digest,
                "accepts": entry["decision"] in accepted,
                "independent": independent,
                "at": utc(entry["at"]),
                "receipt_digest": None,
            }
        )
    for decision in registry.decisions(digest, as_of) if registry else ():
        found.append(
            {
                "kind": decision.decision_type,
                "source": "review_registry",
                "authorizes": decision.subject_digest,
                "applies": decision.subject_digest == digest,
                "accepts": True,  # a registry returns decisions that count
                "independent": None,
                "at": decision.decided_at,
                "receipt_digest": decision.receipt_digest,
            }
        )
    return found


def _receipts(
    files: EvidenceFiles,
    document: Mapping[str, Any],
    state: str,
    approvals: list[dict[str, Any]],
    f: Findings,
) -> list[dict[str, str]]:
    """Records an edition needs. Release records are due only once it is released."""
    edition, release = document["edition"], document["release"]
    folder = f"{EDITIONS}/{edition['study']}/v{edition['version']}/provenance/runs"
    found = []
    for run in edition["runs"]:
        present = _digest_of(files, f"{folder}/{run['run_id']}.json") is not None
        if not present:
            f.fail("receipts", R.EDITIONS_RECEIPT_MISSING, f"run {run['run_id']}")
        state_of_run = "PRESENT" if present else "MISSING"
        found.append({"name": f"run {run['run_id']}", "state": state_of_run})
    due = state in ("released", "superseded", "withdrawn")
    given = [item for item in approvals if item["source"] == "release_section"]
    replay = (release or {}).get("machine_replay")
    states = {
        "machine_replay": None if replay is None else replay["matched"] is True,
        **{
            kind: next((a["accepts"] and a["applies"] for a in given if a["kind"] == kind), None)
            for kind in ("methods_review", "editorial_approval")
        },
        "release_asset": True if release and release["asset"] else None,
    }
    for name, good in states.items():
        found.append(
            {"name": name, "state": {None: "MISSING", True: "PRESENT", False: "REJECTED"}[good]}
        )
        if good is None:
            f.unknown("receipts", R.EDITIONS_RECEIPT_MISSING, name, required=due)
        elif not good and due:
            f.fail("receipts", R.EDITIONS_APPROVAL_REJECTED, name)
    f.settle("receipts")
    return found


def _release(
    document: Mapping[str, Any], state: str, seen: Mapping[str, Any], as_of: str, f: Findings
) -> dict[str, Any]:
    edition, release = document["edition"], document["release"]
    expected = f"edition/{edition['study']}/v{edition['version']}"
    tags = {tag["name"]: tag["commit"] for tag in seen["tags"] if tag["observed_at"] <= as_of}
    if release is not None and release["tag"] != expected:
        f.fail("release-tag", R.EDITIONS_TAG_UNRELATED, release["tag"])
    if state in ("released", "superseded", "withdrawn"):
        public = any(
            item["tag"] == expected and not item["draft"] and item["observed_at"] <= as_of
            for item in seen["releases"]
        )
        if expected not in tags or not public:
            f.unknown("release-tag", R.EDITIONS_TAG_UNOBSERVED, expected)
    elif expected in tags:
        # A tag alone releases nothing, and nothing recorded explains it.
        f.fail("release-tag", R.EDITIONS_TAG_UNRELATED, expected)
    f.settle("release-tag")
    published = utc(release["published_at"]) if release else None
    return {
        "expected_tag": expected,
        "tag_commit": tags.get(expected),
        "published_at": published if published and published <= as_of else None,
        "unrelated_tags": sum(name != expected for name in tags),
    }


def _publication(
    files: EvidenceFiles, path: str, seen: Mapping[str, Any], as_of: str, f: Findings
) -> dict[str, Any]:
    """What the public site showed, from the deployments and files someone observed."""
    runs = sorted(
        (run for run in seen["deployments"] if run["finished_at"] <= as_of),
        key=lambda run: (run["finished_at"], run["run_id"]),
    )
    # A run that never published leaves the previous one in place.
    public = [run for run in runs if run["publish"] == "success"]
    current = public[-1] if public else None
    if current is None:
        state = "not_observed"
    elif current["postverify"] == "failure":
        state = "failed_postverify"
        f.fail("deployment", R.EDITIONS_POSTVERIFY_FAILED, current["run_id"], required=False)
    elif current["postverify"] != "success":
        state = "unverified"
    else:
        state = "rolled_back" if current["kind"] == "rollback" else "verified"
    served = [
        item for item in seen["served"] if item["path"] == path and item["observed_at"] <= as_of
    ]
    matches = None
    if served:
        matches = max(served, key=lambda i: i["observed_at"])["digest"] == _digest_of(files, path)
        if not matches:
            f.fail("served", R.EDITIONS_SERVED_MISMATCH, path, required=False)
    return {
        "state": state,
        "run_id": current["run_id"] if current else None,
        "commit": current["commit"] if current else None,
        "later_run_failed": bool(runs) and runs[-1] is not current,
        "served_matches": matches,
    }


def _issues(files: EvidenceFiles, slug: Any) -> list[dict[str, Any]]:
    try:
        issues = parse_record(files.read(ISSUES), ISSUES)
    except OcError:
        return []
    return [
        {"number": issue["number"], "tag": f"edition-{issue['number']}", "commit": issue["commit"]}
        for issue in issues
        if any(article["slug"] == slug for article in issue["articles"])
    ]


def _index(
    files: EvidenceFiles, study: str, version: str, digest: str, status: str, f: Findings
) -> str | None:
    try:
        entry = parse_object(files.read(INDEX), INDEX)[study]["versions"][version]
        recorded = text_or_none(entry["status"])
        if sha256_ref(entry["edition_digest"], INDEX) != digest or recorded != status:
            f.fail("index", R.EDITIONS_INDEX_MISMATCH, version)
    except (OcError, KeyError, TypeError):
        f.unknown("index", R.EDITIONS_INDEX_MISMATCH, version)
        return None
    f.settle("index")
    return recorded


def trace_edition(
    files: EvidenceFiles,
    study: str,
    version: str,
    *,
    as_of: str,
    observations: Any = None,
    registry: ReviewRegistry | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    """Everything known about one edition at `as_of`, and whether `label` is true of it."""
    parse_time(as_of, "as_of")
    seen = _NOTHING_SEEN if observations is None else observations
    validate(seen, OBSERVATIONS)
    path = f"{EDITIONS}/{study}/v{version}/edition.json"
    if path not in files.below(f"{EDITIONS}/{study}"):
        raise OcError(R.EDITIONS_UNKNOWN, "no such edition", where=path)
    f, document = Findings(), parse_object(files.read(path), path)
    try:
        body = _trace(files, document, path, as_of, seen, registry, f)
    except (KeyError, TypeError, AttributeError, ValueError):
        raise OcError(R.EDITIONS_RECORD_INVALID, "not an edition manifest", where=path) from None
    if (body["study"], body["version"]) != (study, version):
        f.fail("edition-digest", R.EDITIONS_DIGEST_MISMATCH, "study and version")
    body["label"] = _label(label, body, f) if label is not None else None
    body |= {"findings": f.to_list(), "verdict": f.verdict.value}
    result = body | {"trace_digest": digest_object("editions.trace", body)}
    validate(result, "v1/editions/trace.schema.json")
    return result


def _trace(
    files: EvidenceFiles,
    document: Mapping[str, Any],
    path: str,
    as_of: str,
    seen: Mapping[str, Any],
    registry: ReviewRegistry | None,
    f: Findings,
) -> dict[str, Any]:
    edition, release = document["edition"], document["release"]
    digest = edition_digest(json.loads(files.read(path))["edition"])
    if digest != sha256_ref(document["edition_digest"], path):
        f.fail("edition-digest", R.EDITIONS_DIGEST_MISMATCH, path)
    f.settle("edition-digest")
    editions = _manifests(files, edition["study"])
    # The index describes today, so it is compared with the state without a time limit.
    today = _status(document, editions, "9999-12-31T23:59:59Z", Findings())
    recorded = _index(files, edition["study"], edition["version"], digest, today, f)
    package, protocol, result = _evidence(files, edition, f)
    article = _article(files, edition, package, f)
    lineage = _lineage(files, edition, result["digest"], as_of, f)

    state: str | None = _status(document, editions, as_of, f)
    approvals = _approvals(release, digest, registry, as_of, f)
    receipts = _receipts(files, document, str(state), approvals, f)
    if state == "candidate" and any(
        item["kind"] == REVIEW and item["source"] == "review_registry" for item in approvals
    ):
        state = "reviewed"
    published = _release(document, str(state), seen, as_of, f)
    if str(utc(edition["dates"]["run_completed_at"])) > as_of:
        f.unknown("as-of", R.EDITIONS_NOT_YET, as_of)
        state = None
    for check in ("release", "approvals", "as-of"):
        f.settle(check)
    return {
        "schema_version": "1.0",
        "study": edition["study"],
        "version": edition["version"],
        "as_of": as_of,
        "path": path,
        "edition_digest": digest,
        "class": edition["class"],
        "state": state,
        "recorded_status": recorded,
        "protocol": protocol,
        "article": article,
        "result": result,
        "lineage": lineage,
        "approvals": approvals,
        "receipts": receipts,
        "release": published,
        "publication": _publication(files, path, seen, as_of, f),
        "publication_issues": _issues(files, edition["article"]["slug"]),
    }


def _label(label: str, body: Mapping[str, Any], f: Findings) -> dict[str, Any]:
    """Whether readers may be told this. `live` needs a release that is really served."""
    if label == "live":
        publication = body["publication"]
        holds = (
            body["state"] == "released"
            and publication["state"] in ("verified", "rolled_back")
            and publication["served_matches"] is True
        )
    else:
        holds = label == body["state"]
    if holds and f.verdict is not Outcome.PASS:
        holds = False  # the records behind the label do not hold together
    if not holds:
        f.fail("label", R.EDITIONS_LABEL_UNSUPPORTED, label)
    f.settle("label")
    return {"claimed": label, "holds": holds}
