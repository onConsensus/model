"""Trace one research edition through everything it rests on.

The website decides what an edition is. This module reads its records, checks
that they agree, and says what is missing. It never changes a status.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import Outcome, check_version, parse_time
from oc.core.errors import OcError
from oc.core.interfaces import ReviewRegistry
from oc.core.schema import validate
from oc.editions.reasons import EditionsReason as R
from oc.manifest.catalog import build_catalog
from oc.manifest.findings import Findings
from oc.manifest.package import Package, read_package
from oc.manifest.records import (
    STUDY,
    EvidenceFiles,
    GitFiles,
    parse_object,
    parse_record,
    sha256_ref,
    text_or_none,
)
from oc.manifest.runs import RUN_ID, read_run

EDITIONS = "methodology/editions"
INDEX = "_data/research_editions.json"
ISSUES = "_data/publication_editions.json"
LABELS = ("rehearsal", "candidate", "reviewed", "released", "superseded", "withdrawn", "live")
OBSERVATIONS = "v1/editions/observations.schema.json"
REVIEW = "scientific_review"
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")
_RELEASED = frozenset({"released", "superseded", "withdrawn"})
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
        return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        raise OcError(R.EDITIONS_RECORD_INVALID, "not a time with an offset") from None


def _digest_of(files: EvidenceFiles, path: str) -> str | None:
    try:
        return digest_bytes(files.read(path))
    except OcError:
        return None


def _manifests(files: EvidenceFiles, study: str, f: Findings) -> dict[str, dict[str, Any]]:
    """Every edition of the study, by digest."""
    found = {}
    for path in files.below(f"{EDITIONS}/{study}"):
        if path.endswith("/edition.json"):
            data = files.read(path)
            document = parse_object(data, path)
            # Digests cover the original numbers, so they need the plain reading.
            body = json.loads(data)["edition"]
            digest = edition_digest(body)
            if (
                body["study"] != study
                or path != f"{EDITIONS}/{study}/v{body['version']}/edition.json"
                or not _VERSION.fullmatch(body["version"])
                or digest in found
            ):
                f.fail("edition-digest", R.EDITIONS_DIGEST_MISMATCH, path)
                continue
            found[digest] = document
    return found


def _status(
    document: Mapping[str, Any],
    digest: str,
    editions: Mapping[str, Mapping[str, Any]],
    as_of: str,
    f: Findings,
) -> str:
    """Compare the successor's own record with the predecessor's recorded link."""
    edition, release = document["edition"], document["release"]
    if type(edition["rehearsal"]) is not bool:
        raise OcError(R.EDITIONS_RECORD_INVALID, "rehearsal must be a boolean")
    if edition["rehearsal"]:
        if release is not None:
            f.fail("release", R.EDITIONS_REHEARSAL_RELEASED, "release")
        return "rehearsal"
    published = utc(release["published_at"]) if release else None
    if published is None or published > as_of:
        return "candidate"

    pointer = release["superseded_by"]
    named = sha256_ref(pointer["edition_digest"], "superseded_by") if pointer else None
    eligible = {}
    for successor_digest, successor in editions.items():
        newer, released = successor["edition"], successor["release"]
        relation = newer["supersedes"]
        if not relation or sha256_ref(relation["edition_digest"], "supersedes") != digest:
            continue
        replacement_time = utc(released["published_at"]) if released else None
        if replacement_time is None or replacement_time > as_of:
            continue
        if (
            successor_digest != sha256_ref(successor["edition_digest"], "successor")
            or newer["rehearsal"] is not False
            or released["tag"] != f"edition/{newer['study']}/v{newer['version']}"
            or relation["version"] != edition["version"]
            or successor_digest == digest
            or replacement_time < published
            or _version_key(newer["version"]) <= _version_key(edition["version"])
            or relation["kind"] not in ("correction", "amendment", "withdrawal")
        ):
            f.fail("release", R.EDITIONS_SUCCESSOR_CONFLICT, "successor")
            continue
        eligible[successor_digest] = (newer["version"], relation["kind"])

    if len(eligible) > 1:
        f.fail("release", R.EDITIONS_SUCCESSOR_CONFLICT, "multiple released successors")
        return "superseded"
    if eligible:
        actual, (version, kind) = next(iter(eligible.items()))
        if named != actual or pointer["version"] != version:
            f.fail("release", R.EDITIONS_SUCCESSOR_CONFLICT, "superseded_by")
        return "withdrawn" if kind == "withdrawal" else "superseded"
    if named is not None:
        newer_record = editions.get(named)
        if newer_record is None or newer_record["release"] is None:
            f.unknown("release", R.EDITIONS_SUCCESSOR_UNKNOWN, str(pointer["version"]))
            return "superseded"
        replaced = utc(newer_record["release"]["published_at"])
        if replaced is not None and replaced <= as_of:
            f.fail("release", R.EDITIONS_SUCCESSOR_CONFLICT, "supersedes")
            return "superseded"
    return "released"


def _check_predecessor(
    document: Mapping[str, Any],
    digest: str,
    editions: Mapping[str, Mapping[str, Any]],
    state: str,
    f: Findings,
) -> None:
    edition = document["edition"]
    relation = edition["supersedes"]
    if relation is None or state not in _RELEASED:
        return
    named = sha256_ref(relation["edition_digest"], "supersedes")
    previous = editions.get(named)
    if previous is None or previous["release"] is None:
        f.unknown("release", R.EDITIONS_SUCCESSOR_UNKNOWN, "supersedes")
        return
    before, release = previous["edition"], previous["release"]
    backlink = release["superseded_by"]
    old_time, new_time = utc(release["published_at"]), utc(document["release"]["published_at"])
    if (
        named != sha256_ref(previous["edition_digest"], "predecessor")
        or before["version"] != relation["version"]
        or before["rehearsal"] is not False
        or release["tag"] != f"edition/{before['study']}/v{before['version']}"
        or _version_key(before["version"]) >= _version_key(edition["version"])
        or relation["kind"] not in ("correction", "amendment", "withdrawal")
        or old_time is None
        or new_time is None
        or old_time > new_time
        or not backlink
        or backlink["version"] != edition["version"]
        or sha256_ref(backlink["edition_digest"], "superseded_by") != digest
    ):
        f.fail("release", R.EDITIONS_SUCCESSOR_CONFLICT, "predecessor")


def _version_key(version: str) -> tuple[int, str, int, str]:
    major, minor = version.split(".")
    return len(major), major, len(minor), minor


def _article(
    files: EvidenceFiles, edition: Mapping[str, Any], package: Package, state: str, f: Findings
) -> dict[str, Any]:
    article, study = edition["article"], edition["study"]
    path, recorded = article["source_path"], sha256_ref(article["sha256"], "article")
    current = _digest_of(files, path)
    posts = [
        name
        for name in files.below("_posts")
        if name.endswith(f"-{article['slug']}.md") and name.count("/") == 1
    ]
    if not path.startswith("_posts/") and (current is None or (state in _RELEASED and posts)):
        current = _digest_of(files, posts[0]) if len(posts) == 1 else None
    claims = f"methodology/{study}/claims.json"
    in_package = package.files.get(f"inputs/{path}")
    archived_claims = package.files.get(f"inputs/{claims}")
    historical = state in ("superseded", "withdrawn")
    for subject, now, archived, expected in (
        (path, current, in_package, recorded),
        (
            claims,
            _digest_of(files, claims),
            archived_claims,
            sha256_ref(article["claims_sha256"], "claims"),
        ),
    ):
        if now != expected:
            f.fail(
                "article-current",
                R.EDITIONS_STALE,
                subject,
                required=not (historical and archived is not None and archived.digest == expected),
            )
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
    latest_time = max((row["completed_at"] for row in then), default=None)
    latest = [row for row in then if row["completed_at"] == latest_time]
    newest = latest[0] if len(latest) == 1 else None
    if len(latest) > 1:
        f.unknown("lineage", R.EDITIONS_PACKAGE_ORDER_AMBIGUOUS, str(latest_time), required=False)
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
        if (
            release
            and utc(release["published_at"]) is not None
            and (str(utc(entry["at"])) > str(utc(release["published_at"])))
        ):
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
        if (
            decision.subject_digest != digest
            or decision.decided_at > as_of
            or (decision.expires is not None and decision.expires <= as_of)
            or (decision.decision_type == REVIEW and decision.role != "scientific_reviewer")
        ):
            f.unknown(
                "approvals", R.EDITIONS_APPROVAL_REJECTED, decision.decision_type, required=False
            )
            continue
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
    package: Package,
    approvals: list[dict[str, Any]],
    f: Findings,
) -> list[dict[str, str]]:
    """Records an edition needs. Release records are due only once it is released."""
    edition, release = document["edition"], document["release"]
    folder = f"{EDITIONS}/{edition['study']}/v{edition['version']}/provenance/runs"
    found = []
    primary = [run for run in edition["runs"] if run.get("role") == "primary"]
    if (primary or any("role" in run for run in edition["runs"])) and len(primary) != 1:
        f.fail("receipts", R.EDITIONS_RUN_MISMATCH, "primary run")
    if not edition["runs"]:
        f.unknown("receipts", R.EDITIONS_RECEIPT_MISSING, "primary run")
    seen: set[tuple[str, str]] = set()
    for run in edition["runs"]:
        run_id = str(run["run_id"])
        if not RUN_ID.fullmatch(run_id):
            f.fail("receipts", R.EDITIONS_RUN_MISMATCH, "run ID")
            continue
        path = f"{folder}/{run_id}.json"
        name = f"run {run_id}"
        try:
            record = read_run(files.read(path), path)
        except OcError as error:
            missing = error.code.value in ("SOURCE_MISSING", "ENGINEERING_FILE_UNKNOWN")
            code = R.EDITIONS_RECEIPT_MISSING if missing else R.EDITIONS_RUN_MISMATCH
            f.fail("receipts", code, name)
            found.append({"name": name, "state": "MISSING" if missing else "REJECTED"})
            continue
        number = str(run.get("attempt") or package.receipt.get("attempt"))
        key = (run_id, number)
        selected = next((item for item in record.attempts if str(item.number) == number), None)
        joined = (
            key not in seen
            and record.run_id == run_id
            and selected is not None
            and selected.head_sha == run.get("source_commit", package.source_commit)
            and selected.conclusion == run.get("conclusion", selected.conclusion)
            and selected.started_at == utc(run.get("started_at", selected.started_at))
            and selected.completed_at == utc(run.get("completed_at", selected.completed_at))
        )
        if run in primary and selected is not None:
            joined = joined and (
                utc(edition["dates"]["run_completed_at"]) == selected.completed_at
                and (
                    edition["dates"].get("run_started_at") is None
                    or utc(edition["dates"]["run_started_at"]) == selected.started_at
                )
            )
        if run in primary or not any("role" in item for item in edition["runs"]):
            joined = joined and (
                key == (str(package.receipt.get("run_id")), str(package.receipt.get("attempt")))
                and (
                    run.get("receipt_sha256") is None
                    or sha256_ref(run["receipt_sha256"], "receipt") == package.receipt_digest
                )
            )
        if not joined:
            f.fail("receipts", R.EDITIONS_RUN_MISMATCH, name)
        found.append({"name": name, "state": "PRESENT" if joined else "REJECTED"})
        seen.add(key)
    due = state in _RELEASED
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
    files: EvidenceFiles,
    path: str,
    document: Mapping[str, Any],
    state: str,
    seen: Mapping[str, Any],
    as_of: str,
    f: Findings,
    digest: str,
) -> dict[str, Any]:
    edition, release = document["edition"], document["release"]
    expected = f"edition/{edition['study']}/v{edition['version']}"
    all_tags = {tag["name"] for tag in seen["tags"] if tag["observed_at"] <= as_of}
    tags = [item for item in seen["tags"] if item["name"] == expected]
    releases = [item for item in seen["releases"] if item["tag"] == expected]
    tag = _latest(tags, "observed_at", as_of, f, "release-tag", expected)
    observed = _latest(releases, "observed_at", as_of, f, "release-tag", expected)
    tag_commits = {
        item["commit"] for item in tags if parse_time(item["observed_at"]) <= parse_time(as_of)
    }
    release_times = {
        item["published_at"]
        for item in releases
        if not item["draft"] and parse_time(item["observed_at"]) <= parse_time(as_of)
    }
    if len(tag_commits) > 1 or len(release_times) > 1:
        f.fail("release-tag", R.EDITIONS_RELEASE_HISTORY_CONFLICT, expected)
        tag = None if len(tag_commits) > 1 else tag
    published = utc(release["published_at"]) if release else None
    if release is not None and release["tag"] != expected:
        f.fail("release-tag", R.EDITIONS_TAG_UNRELATED, release["tag"])
    if state in _RELEASED:
        if tag is None or observed is None or observed["draft"]:
            f.unknown("release-tag", R.EDITIONS_TAG_UNOBSERVED, expected)
        elif (
            observed["published_at"] != published
            or observed["observed_at"] < str(published)
            or (
                release["asset"] is not None
                and (
                    sha256_ref(release["asset"]["sha256"], "asset") not in observed["asset_digests"]
                )
            )
        ):
            f.fail("release-tag", R.EDITIONS_RELEASE_OBSERVATION_MISMATCH, expected)
        if tag is not None and isinstance(files, GitFiles):
            try:
                tag_bytes = files.read_at(tag["commit"], path)
                at_tag = parse_object(tag_bytes, path)
            except OcError:
                f.unknown("release-tag", R.EDITIONS_REVISION_UNAVAILABLE, expected)
            else:
                release_at_tag = at_tag.get("release")
                if (
                    not isinstance(release_at_tag, dict)
                    or edition_digest(json.loads(tag_bytes).get("edition")) != digest
                    or release_at_tag.get("tag") != expected
                    or utc(release_at_tag.get("published_at")) != published
                ):
                    f.fail("release-tag", R.EDITIONS_RELEASE_OBSERVATION_MISMATCH, expected)
    elif expected in all_tags:
        f.fail("release-tag", R.EDITIONS_TAG_UNRELATED, expected)
    elif observed is not None and not observed["draft"]:
        f.unknown("release-observation", R.EDITIONS_TAG_UNOBSERVED, expected, required=False)
    f.settle("release-tag")
    return {
        "expected_tag": expected,
        "tag_commit": tag["commit"] if tag else None,
        "published_at": published if published and published <= as_of else None,
        "unrelated_tags": len(all_tags - {expected}),
    }


def _latest(
    items: Iterable[Mapping[str, Any]],
    field: str,
    as_of: str,
    f: Findings,
    check: str,
    subject: str,
) -> Mapping[str, Any] | None:
    available = [item for item in items if parse_time(item[field]) <= parse_time(as_of)]
    if not available:
        return None
    newest = max(item[field] for item in available)
    ties = [item for item in available if item[field] == newest]
    if any(item != ties[0] for item in ties[1:]):
        f.fail(
            "observations",
            R.EDITIONS_OBSERVATION_AMBIGUOUS,
            subject,
            required=check == "release-tag",
        )
        return None
    return ties[0]


def _publication(
    files: EvidenceFiles,
    path: str,
    seen: Mapping[str, Any],
    as_of: str,
    published: str | None,
    f: Findings,
    edition_id: str,
) -> tuple[dict[str, Any], bool]:
    """What the public site showed, from the deployments and files someone observed."""
    runs = [
        run for run in seen["deployments"] if parse_time(run["finished_at"]) <= parse_time(as_of)
    ]
    public = [run for run in runs if run["publish"] == "success"]
    current = _latest(public, "finished_at", as_of, f, "deployment", "Pages publishes")
    if current is not None:
        identity = (current["run_id"], current.get("attempt", 1))
        related = [run for run in runs if (run["run_id"], run.get("attempt", 1)) == identity]
        if any(run != current for run in related):
            f.fail(
                "deployment", R.EDITIONS_OBSERVATION_AMBIGUOUS, current["run_id"], required=False
            )
            current = None
    if current is None:
        state = "not_observed"
    elif current["postverify"] == "failure":
        state = "failed_postverify"
        f.fail("deployment", R.EDITIONS_POSTVERIFY_FAILED, current["run_id"], required=False)
    elif current["postverify"] != "success":
        state = "unverified"
    else:
        state = "rolled_back" if current["kind"] == "rollback" else "verified"
    served = _latest(
        (item for item in seen["served"] if item["path"] == path),
        "observed_at",
        as_of,
        f,
        "served",
        path,
    )
    matches = None
    if served is not None:
        if served.get("commit") and isinstance(files, GitFiles):
            try:
                deployed = files.read_at(served["commit"], path)
                document = parse_object(deployed, path)
                recorded = document.get("release")
                matches = (
                    digest_bytes(deployed) == served["digest"]
                    and edition_digest(json.loads(deployed).get("edition")) == edition_id
                    and isinstance(recorded, dict)
                    and utc(recorded.get("published_at")) == published
                )
            except OcError:
                f.unknown("served", R.EDITIONS_REVISION_UNAVAILABLE, path, required=False)
        else:
            matches = served["digest"] == _digest_of(files, path)
        if matches is False:
            f.fail("served", R.EDITIONS_SERVED_MISMATCH, path, required=False)
    fresh = (
        published is not None
        and current is not None
        and served is not None
        and published <= current["finished_at"] <= served["observed_at"]
        and served.get("commit") == current["commit"]
    )
    if not fresh and published is not None and current is not None and served is not None:
        f.unknown(
            "publication-order", R.EDITIONS_PUBLICATION_SEQUENCE_UNPROVEN, path, required=False
        )
    return {
        "state": state,
        "run_id": current["run_id"] if current else None,
        "commit": current["commit"] if current else None,
        "later_run_failed": any(
            run["publish"] != "success"
            and (current is None or run["finished_at"] > current["finished_at"])
            for run in runs
        ),
        "served_matches": matches,
    }, fresh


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
    include_provenance: bool = False,
) -> dict[str, Any]:
    """Everything known about one edition at `as_of`, and whether `label` is true of it."""
    parse_time(as_of, "as_of")
    seen = _NOTHING_SEEN if observations is None else observations
    check_version(seen)
    validate(seen, OBSERVATIONS)
    if not STUDY.fullmatch(study) or not _VERSION.fullmatch(version):
        raise OcError(R.EDITIONS_UNKNOWN, "a canonical study and edition version are required")
    path = f"{EDITIONS}/{study}/v{version}/edition.json"
    if path not in files.below(f"{EDITIONS}/{study}"):
        raise OcError(R.EDITIONS_UNKNOWN, "no such edition", where=path)
    raw = files.read(path)
    f, document = Findings(), parse_object(raw, path)
    try:
        digest = edition_digest(json.loads(raw)["edition"])
        body, fresh = _trace(
            files, document, path, as_of, seen, registry, f, digest, include_provenance
        )
    except (KeyError, TypeError, AttributeError, ValueError):
        raise OcError(R.EDITIONS_RECORD_INVALID, "not an edition manifest", where=path) from None
    if (body["study"], body["version"]) != (study, version):
        f.fail("edition-digest", R.EDITIONS_DIGEST_MISMATCH, "study and version")
    body["label"] = _label(label, body, fresh, f) if label is not None else None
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
    digest: str,
    include_provenance: bool,
) -> tuple[dict[str, Any], bool]:
    edition, release = document["edition"], document["release"]
    if digest != sha256_ref(document["edition_digest"], path):
        f.fail("edition-digest", R.EDITIONS_DIGEST_MISMATCH, path)
    f.settle("edition-digest")
    editions = _manifests(files, edition["study"], f)
    # The index describes today, so it is compared with the state without a time limit.
    today = _status(document, digest, editions, "9999-12-31T23:59:59Z", Findings())
    recorded = _index(files, edition["study"], edition["version"], digest, today, f)
    package, protocol, result = _evidence(files, edition, f)
    recorded_state = _status(document, digest, editions, as_of, f)
    state: str | None = recorded_state
    _check_predecessor(document, digest, editions, recorded_state, f)
    article = _article(files, edition, package, recorded_state, f)
    lineage = _lineage(files, edition, result["digest"], as_of, f)

    approvals = _approvals(release, digest, registry, as_of, f)
    receipts = _receipts(files, document, str(state), package, approvals, f)
    if state == "candidate" and any(
        item["kind"] == REVIEW and item["source"] == "review_registry" for item in approvals
    ):
        state = "reviewed"
    published = _release(files, path, document, str(state), seen, as_of, f, digest)
    completed = utc(edition["dates"]["run_completed_at"])
    if completed is None or completed > as_of:
        f.unknown("as-of", R.EDITIONS_NOT_YET, as_of)
        state = None
    if published["published_at"] and completed and published["published_at"] < completed:
        f.fail("release", R.EDITIONS_RELEASE_OBSERVATION_MISMATCH, "release before run completion")
    for check in ("release", "approvals", "as-of"):
        f.settle(check)
    publication, fresh = _publication(
        files, path, seen, as_of, published["published_at"], f, digest
    )
    body = {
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
        "publication": publication,
        "publication_issues": _issues(files, edition["article"]["slug"]),
    }
    if include_provenance:
        body["provenance"] = _provenance(files, document, body, package, fresh, f)
    return body, fresh


def _provenance(
    files: EvidenceFiles,
    document: Mapping[str, Any],
    body: Mapping[str, Any],
    package: Package,
    fresh: bool,
    findings: Findings,
) -> dict[str, Any]:
    """Bind the selected experiment separately from later packages and publications."""
    snapshot = getattr(files, "revision", None)
    root = body["edition_digest"]

    def edge(relation: str, origin: str | None, target: str | None, *checks: str) -> dict[str, Any]:
        statuses = {item.outcome for item in findings.items if item.check in checks}
        state = "UNKNOWN"
        if Outcome.FAIL in statuses:
            state = "FAIL"
        elif origin and target and statuses == {Outcome.PASS}:
            state = "PASS"
        return {"relation": relation, "from": origin, "to": target, "outcome": state}

    release_revision = body["release"]["tag_commit"]
    deployment_revision = body["publication"]["commit"]
    edges = [
        edge("registers_protocol", root, body["protocol"]["digest"], "protocol"),
        edge("identifies_article", root, body["article"]["digest"], "article-current"),
        edge("selects_package", root, package.manifest_digest, "package"),
        edge("records_result", package.manifest_digest, body["result"]["digest"], "package"),
        edge(
            "records_run",
            package.receipt_digest,
            f"{package.receipt['run_id']}:{package.receipt['attempt']}",
            "receipts",
        ),
        edge(
            "release_tag",
            root,
            f"git:{release_revision}" if release_revision else None,
            "release-tag",
        ),
    ]
    edges.append(
        {
            "relation": "served_revision",
            "from": root,
            "to": f"git:{deployment_revision}" if deployment_revision else None,
            "outcome": (
                "FAIL"
                if body["publication"]["served_matches"] is False
                else "PASS"
                if fresh
                and body["publication"]["served_matches"] is True
                and body["publication"]["state"] in ("verified", "rolled_back")
                else "UNKNOWN"
            ),
        }
    )
    relation = document["edition"]["supersedes"]
    if body["state"] in _RELEASED and relation is not None:
        edges.append(
            edge(
                f"predecessor_{relation['kind']}",
                root,
                sha256_ref(relation["edition_digest"], "supersedes"),
                "release",
            )
        )
    return {
        "snapshot_revision": snapshot,
        "exact_snapshot": isinstance(snapshot, str) and snapshot.startswith("git:"),
        "package_source_revision": f"git:{package.source_commit}",
        "package_receipt_digest": package.receipt_digest,
        "edges": edges,
    }


def _label(label: str, body: Mapping[str, Any], fresh: bool, f: Findings) -> dict[str, Any]:
    """Whether readers may be told this. `live` needs a release that is really served."""
    if label == "live":
        publication = body["publication"]
        holds = (
            body["state"] == "released"
            and publication["state"] in ("verified", "rolled_back")
            and publication["served_matches"] is True
            and fresh
        )
    else:
        holds = label == body["state"]
    if holds and f.verdict is not Outcome.PASS:
        holds = False  # the records behind the label do not hold together
    if not holds:
        f.fail("label", R.EDITIONS_LABEL_UNSUPPORTED, label)
    f.settle("label")
    return {"claimed": label, "holds": holds}
