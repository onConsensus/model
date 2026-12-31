"""Build the reproducibility manifest of one study in one evidence package.

The manifest keeps five kinds of record apart: the protocol that was
registered, the implementation that ran, the inputs it read, the execution and
its observation. Releases belong to `oc.editions`. A manifest says what a
repetition would need. It never says that one took place.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from oc.core.canonical import canonical_bytes, digest_bytes, digest_object, pretty
from oc.core.contracts import Outcome, SourceRef, check_version
from oc.core.errors import OcError, Reason
from oc.core.interfaces import Action, RightsEvaluator, RightsResult
from oc.core.paths import safe_relpath
from oc.core.schema import validate
from oc.manifest.findings import Findings
from oc.manifest.package import Package
from oc.manifest.provenance import audit_provenance
from oc.manifest.reasons import ManifestReason as R
from oc.manifest.records import (
    HEX64,
    EvidenceFiles,
    exact,
    exists,
    parse_object,
    text_or_none,
)
from oc.manifest.runs import INTERRUPTED, Ledger, RunRecord, bind_ledger, settle_attempt

CONTRACT = "v1/manifest/reproducibility.schema.json"
KIND = "manifest.reproducibility"
REPOSITORY = "onConsensus/website"
AUDIENCE = "operator"
LICENCES = "_third_party/licenses.json"
_LOCKFILES = re.compile(r"(?:.*/)?(go\.sum|go\.mod|Gemfile\.lock|package-lock\.json|.*\.lock)")
_DATA = re.compile(r".*\.(csv|tsv|txt|parquet|npy|npz)")
_CODE = re.compile(r".*\.(py|go|mod|sum|mjs|js|rb)")


class RunState(StrEnum):
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    UNKNOWN = "unknown"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True, slots=True)
class RightsContext:
    """Who decides whether an input may be used, under which policy and when."""

    evaluator: RightsEvaluator
    policy_revision: str
    as_of: str


def source_id(path: str) -> str:
    """A stable source identifier for a repository path."""
    readable = re.sub(r"[^a-z0-9._-]+", "-", path.lower()).strip("-._")[-100:].lstrip("-._")
    return f"{readable or 'file'}-{digest_bytes(path.encode())[7:15]}"


def input_reference(path: str, digest: str, commit: str) -> SourceRef:
    return SourceRef(
        source_id=source_id(path),
        project="onconsensus",
        kind="dataset",
        repository=REPOSITORY,
        revision=f"git:{commit}",
        path=path,
        digest=digest,
        sensitivity="public",
    )


def _protocol(
    files: EvidenceFiles,
    package: Package,
    study: str,
    findings: Findings,
    *,
    strict: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Use a receipt's protocol binding or the archive's single candidate."""
    root = f"methodology/{study}/protocol/"
    pattern = re.compile(rf"inputs/{re.escape(root)}v([1-9][0-9]{{0,8}})\.json")
    versions = {m.string: int(m.group(1)) for n in package.files if (m := pattern.fullmatch(n))}
    if not versions:
        findings.unknown("protocol", R.MANIFEST_PROTOCOL_MISSING, study)
        return None, {}
    protocols = package.receipt.get("protocols")
    named = protocols.get(study) if isinstance(protocols, dict) else None
    if protocols is not None and not isinstance(protocols, dict):
        findings.fail("protocol", R.MANIFEST_RECORD_INVALID, "receipt protocols")
        return None, {}
    if named is not None:
        if not isinstance(named, dict) or not isinstance(named.get("path"), str):
            findings.fail("protocol", R.MANIFEST_RECORD_INVALID, "receipt protocol")
            return None, {}
        name = f"inputs/{named['path']}"
        if name not in versions:
            findings.fail("protocol", R.MANIFEST_PROTOCOL_CHANGED, "receipt protocol")
            return None, {}
        if _bare(named.get("sha256")) != package.files[name].digest:
            findings.fail("protocol", R.MANIFEST_DIGEST_MISMATCH, "receipt protocol")
    elif strict and len(versions) != 1:
        findings.unknown("protocol", R.MANIFEST_PROTOCOL_AMBIGUOUS, study)
        return None, {}
    else:
        name = max(versions, key=versions.__getitem__)
    version = versions[name]
    path = name.removeprefix("inputs/")
    try:
        raw = files.read(f"{package.path}/{name}")
        document = parse_object(raw, path)
    except OcError as error:
        findings.refused("protocol", error, path)
        return None, {}
    digest = package.files[name].digest
    if digest_bytes(raw) != digest:
        findings.fail("protocol", R.MANIFEST_DIGEST_MISMATCH, name)
    valid = _valid_protocol(document)
    if (
        document.get("study") != study
        or type(document.get("version")) is not int
        or document["version"] != version
        or not valid
        or strict
        and document.get("status") != "registered"
    ):
        findings.fail("protocol", R.MANIFEST_RECORD_INVALID, path)
    # A registered protocol never changes, so today's copy must be the same file.
    try:
        if digest_bytes(files.read(path)) != digest:
            findings.fail("protocol", R.MANIFEST_PROTOCOL_CHANGED, path)
    except OcError:
        findings.fail("protocol", R.MANIFEST_PROTOCOL_CHANGED, path)
    findings.settle("protocol", path)
    record = {
        "path": path,
        "version": version,
        "digest": digest,
        "class": text_or_none(document.get("class")),
        "data_exposure": text_or_none(document.get("data_exposure")),
    }
    return record, document if valid else {}


def _valid_protocol(document: Mapping[str, Any]) -> bool:
    for key in ("software", "inclusion", "seed_derivation"):
        if document.get(key) is not None and not isinstance(document[key], dict):
            return False
    inclusion = document.get("inclusion") or {}
    planned = inclusion.get("planned_cases")
    if planned is not None and (type(planned) is not int or planned < 0):
        return False
    runtimes = (document.get("software") or {}).get("runtimes")
    dependencies = (document.get("seed_derivation") or {}).get("depends_on")
    inputs = document.get("inputs")
    return (
        (runtimes is None or isinstance(runtimes, dict))
        and (dependencies is None or isinstance(dependencies, list))
        and (
            inputs is None
            or (
                isinstance(inputs, list)
                and all(
                    isinstance(item, dict) and isinstance(item.get("path"), str) for item in inputs
                )
                and len({item["path"] for item in inputs}) == len(inputs)
            )
        )
    )


def _article(
    files: EvidenceFiles, package: Package, study: str, findings: Findings
) -> dict[str, Any] | None:
    name = f"inputs/methodology/{study}/claims.json"
    if name not in package.files:
        findings.unknown("article", R.MANIFEST_ARTICLE_MISSING, study, required=False)
        return None
    try:
        claims = parse_object(files.read(f"{package.path}/{name}"), name)
    except OcError as error:
        findings.refused("article", error, name)
        return None
    slug = claims.get("article_slug")
    record: dict[str, Any] = {
        "slug": text_or_none(slug),
        "path": None,
        "digest": None,
        "claims_digest": package.files[name].digest,
    }
    if slug is None:  # the website records studies without an article explicitly
        return record
    pattern = re.compile(
        rf"inputs/(_drafts/|_posts/[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}-){re.escape(str(slug))}\.md"
    )
    found = [n for n in sorted(package.files) if pattern.fullmatch(n)]
    if len(found) != 1:
        findings.fail("article", R.MANIFEST_ARTICLE_MISSING, str(slug))
        return record
    findings.ok("article", found[0].removeprefix("inputs/"))
    return record | {
        "path": found[0].removeprefix("inputs/"),
        "digest": package.files[found[0]].digest,
    }


def _confirmed_licences(files: EvidenceFiles, findings: Findings) -> dict[str, bool]:
    """Staged module path to whether a person has confirmed its licence."""
    if not exists(files, LICENCES):
        return {}
    try:
        modules = parse_object(files.read(LICENCES), LICENCES).get("modules")
    except OcError as error:
        findings.refused("input-rights", error, LICENCES)
        return {}
    confirmed: dict[str, bool] = {}
    if not isinstance(modules, list):
        findings.fail("input-rights", R.MANIFEST_RECORD_INVALID, LICENCES)
        return confirmed
    for module in modules:
        if not isinstance(module, dict) or not isinstance(module.get("files"), dict):
            findings.fail("input-rights", R.MANIFEST_RECORD_INVALID, LICENCES)
            continue
        for item in module["files"].values():
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                findings.fail("input-rights", R.MANIFEST_RECORD_INVALID, LICENCES)
                continue
            path = f"_third_party/go-modules/{item['path']}"
            confirmed[path] = bool(module.get("confirmed_by"))
    return confirmed


def _declared_inputs(
    files: EvidenceFiles,
    package: Package,
    study: str,
    protocol: Mapping[str, Any],
    rights: RightsContext | None,
    findings: Findings,
) -> list[dict[str, Any]]:
    """The inputs a protocol names, where their bytes are and what is known of the rights."""
    declared: list[dict[str, Any]] = []
    licences = _confirmed_licences(files, findings)
    commit = package.source_commit or ""
    for entry in protocol.get("inputs") or []:
        path, promised = str(entry.get("path")), str(entry.get("sha256"))
        digest = f"sha256:{promised}" if HEX64.fullmatch(promised) else None
        try:
            safe_relpath(path)
        except OcError:
            findings.fail("declared-inputs", R.MANIFEST_PATH_UNSAFE, "protocol input")
            continue
        permission = RightsResult.UNKNOWN
        if rights is not None and digest is not None and commit:
            decision = rights.evaluator.evaluate(
                input_reference(path, digest, commit),
                None,
                Action.RETRIEVE_LOCAL,
                AUDIENCE,
                rights.as_of,
                rights.policy_revision,
            )
            if decision.policy_revision == rights.policy_revision and (
                decision.expires is None or rights.as_of < decision.expires
            ):
                permission = decision.result
        copy = package.files.get(f"inputs/{path}")
        location, observed = "unverified", None
        if copy is not None:
            location, observed = "package", copy.digest
        elif permission is RightsResult.ALLOW:
            try:
                observed, location = digest_bytes(files.read(path)), "repository"
            except OcError:
                location = "missing"
        if location == "missing":
            findings.fail("declared-inputs", R.MANIFEST_INPUT_MISSING, path)
        elif observed is not None and observed != digest:
            findings.fail("declared-inputs", R.MANIFEST_INPUT_CHANGED, path)

        if permission is RightsResult.DENY:
            findings.fail("input-rights", R.MANIFEST_RIGHTS_DENIED, path)
        elif permission is RightsResult.UNKNOWN:
            findings.unknown("input-rights", R.MANIFEST_RIGHTS_UNKNOWN, path)
        if licences.get(path) is False:
            findings.unknown("input-licence", R.MANIFEST_LICENCE_UNCONFIRMED, path, required=False)
        declared.append(
            {
                "path": path,
                "source_id": source_id(path),
                "digest": digest,
                "location": location,
                "stated_licence": text_or_none(entry.get("license")),
                "stated_redistributable": entry.get("redistributable") is True,
                "permission": permission.value,
            }
        )
    named = {item["path"] for item in declared}
    for name in sorted(package.files):
        path = name.removeprefix("inputs/")
        # A dataset the protocol does not name has no recorded licence at all.
        if (
            name.startswith(f"inputs/methodology/{study}/")
            and _DATA.fullmatch(path)
            and path not in named
        ):
            findings.unknown("input-rights", R.MANIFEST_RIGHTS_UNKNOWN, path)
            declared.append(
                {
                    "path": path,
                    "source_id": source_id(path),
                    "digest": package.files[name].digest,
                    "location": "package",
                    "stated_licence": None,
                    "stated_redistributable": False,
                    "permission": RightsResult.UNKNOWN.value,
                }
            )
    if not protocol:  # nothing was declared, which is not the same as needing nothing
        findings.unknown("declared-inputs", R.MANIFEST_PROTOCOL_MISSING, study)
        findings.unknown("input-rights", R.MANIFEST_RIGHTS_UNKNOWN, study)
    findings.settle("declared-inputs")
    findings.settle("input-rights")
    return declared


def _toolchain(
    package: Package, protocol: Mapping[str, Any], study: str, findings: Findings
) -> dict[str, Any]:
    receipt = package.receipt
    recorded = receipt.get("runtimes")
    runtimes = (
        {str(k): str(v) for k, v in recorded.items() if v} if isinstance(recorded, dict) else {}
    )
    if not runtimes:
        findings.unknown("toolchain", R.MANIFEST_TOOLCHAIN_MISSING, "runtimes")
    promised = (protocol.get("software") or {}).get("runtimes") or {}
    for tool, version in sorted(promised.items()):
        seen = runtimes.get(tool)
        if seen is None:
            findings.unknown("toolchain", R.MANIFEST_TOOLCHAIN_MISSING, tool)
        elif str(version) not in re.findall(r"[0-9]+(?:\.[0-9]+)+", seen):
            findings.fail("toolchain", R.MANIFEST_TOOLCHAIN_MISMATCH, tool)
    modules: dict[tuple[str, str], str] = {}
    folder = f"methodology/{study}"
    dependencies = receipt.get("go_dependencies")
    for directory, record in dependencies.items() if isinstance(dependencies, dict) else ():
        if directory != folder and not directory.startswith(folder + "/"):
            continue
        if not isinstance(record, dict) or not isinstance(record.get("modules"), list):
            findings.fail("toolchain", R.MANIFEST_RECORD_INVALID, "go_dependencies")
            continue
        for module in record["modules"]:
            if not isinstance(module, dict) or not isinstance(module.get("path"), str):
                findings.fail("toolchain", R.MANIFEST_RECORD_INVALID, "go_dependencies")
                continue
            if module.get("version"):  # the study's own module has none
                key = (module["path"], str(module["version"]))
                total = text_or_none(module.get("sum")) or ""
                if modules.setdefault(key, total) != total:
                    findings.fail("toolchain", R.MANIFEST_TOOLCHAIN_MISMATCH, key[0])
    lockfiles = [
        {"path": name.removeprefix("inputs/"), "digest": item.digest}
        for name, item in sorted(package.files.items())
        if _LOCKFILES.fullmatch(name)
        and (name.startswith(f"inputs/{folder}/") or name == "inputs/Gemfile.lock")
    ]
    if modules and not any(item["path"].endswith("go.sum") for item in lockfiles):
        findings.unknown("toolchain", R.MANIFEST_TOOLCHAIN_MISSING, "go.sum")
    raw_image = receipt.get("runner_image")
    image = raw_image if isinstance(raw_image, dict) else {}
    image_digest = _bare(image.get("sha256"))
    if image_digest is None:
        findings.unknown("environment", R.MANIFEST_IMAGE_UNPINNED, "runner_image", required=False)
    else:
        findings.ok("environment", "runner_image")
    findings.settle("toolchain")
    return {
        "runtimes": runtimes,
        "platform": text_or_none(receipt.get("platform")),
        "machine": text_or_none(receipt.get("machine")),
        "image": {
            "name": text_or_none(image.get("os")),
            "version": text_or_none(image.get("version")),
            "digest": image_digest,
        },
        "lockfiles": lockfiles,
        "modules": [
            {"path": path, "version": version, "sum": text_or_none(total)}
            for (path, version), total in sorted(modules.items())
        ],
    }


def _seeds(
    protocol: Mapping[str, Any], result: Mapping[str, Any], ledger: Ledger | None, f: Findings
) -> dict[str, Any]:
    rule = protocol.get("seed_derivation")
    sampled = (protocol.get("inclusion") or {}).get("kind") == "sample"
    commit = text_or_none(result.get("seed_commit"))
    if sampled and (not rule or commit is None):
        f.unknown("seeds", R.MANIFEST_SEED_MISSING, "seed_commit")
    else:
        f.ok("seeds")
    used = (
        {str(row["seed"]) for row in ledger.rows if row.get("seed") is not None} if ledger else ()
    )
    return {
        "rule": text_or_none((rule or {}).get("rule")),
        "depends_on": [str(item) for item in (rule or {}).get("depends_on") or []],
        "seed_commit": commit,
        "distinct_in_ledger": len(used),
    }


def _state(
    findings: Findings, conclusion: str | None, ledger: Ledger | None, ledger_bound: bool
) -> RunState:
    """What happened to the run. Good results do not hide a stopped or failed execution."""
    if conclusion in INTERRUPTED:
        return RunState.PARTIAL
    if conclusion not in (None, "success"):
        return RunState.FAILED
    if any(i.code == R.MANIFEST_CONTROL_FAILED for i in findings.items):
        return RunState.FAILED
    if ledger and (not ledger_bound or ledger.counts["failed"]):
        return RunState.PARTIAL
    if conclusion is None:
        return RunState.UNKNOWN
    return RunState.COMPLETED


def build_manifest(
    files: EvidenceFiles,
    package: Package,
    study: str,
    *,
    run: RunRecord | None = None,
    ledger: Ledger | None = None,
    rights: RightsContext | None = None,
    include_record_digests: bool = False,
    include_provenance: bool = False,
) -> dict[str, Any]:
    """Describe one study of one package.

    Callers that digest legacy manifests can keep their existing representation.
    Set include_record_digests to bind the original run record and ledger bytes.
    """
    entry = package.result(study)
    if entry is None:
        raise OcError(R.MANIFEST_STUDY_UNKNOWN, "the package has no single result for this study")
    findings = Findings()
    findings.extend(package.findings.items)
    if ledger is not None:
        findings.extend(ledger.findings.items)
    protocol, document = _protocol(files, package, study, findings, strict=include_provenance)
    article = _article(files, package, study, findings)
    inputs = _declared_inputs(files, package, study, document, rights, findings)
    toolchain = _toolchain(package, document, study, findings)

    result_name = f"results/{study}.json"
    try:
        raw = files.read(f"{package.path}/{result_name}")
        result = parse_object(raw, result_name)
        if (
            result_name not in package.files
            or digest_bytes(raw) != package.files[result_name].digest
        ):
            findings.fail("package-results", R.MANIFEST_RESULT_MISMATCH, result_name)
    except OcError as error:
        findings.refused("package-results", error, result_name)
        result = {}
    controls = entry.get("controls")
    verdicts = controls if isinstance(controls, dict) else {}
    if not verdicts:
        findings.unknown("controls", R.MANIFEST_CONTROLS_MISSING, study)
    for name, verdict in sorted(verdicts.items()):
        if verdict is not True:
            findings.fail("controls", R.MANIFEST_CONTROL_FAILED, name)
    findings.settle("controls")
    attempt, attempts = settle_attempt(package.receipt, run, findings)

    receipt, observed = package.receipt, package.files.get(result_name)
    folder = f"inputs/methodology/{study}/"
    inclusion = document.get("inclusion") or {}
    planned = inclusion.get("planned_cases")
    ledger_bound = ledger is not None and bind_ledger(ledger, receipt, planned, findings)
    seeds = _seeds(document, result, ledger if ledger_bound else None, findings)
    provenance = (
        audit_provenance(package, document, result, ledger, ledger_bound, findings)
        if include_provenance
        else None
    )
    state = _state(findings, attempt.conclusion if attempt else None, ledger, ledger_bound)
    if include_provenance and state is RunState.COMPLETED:
        if ledger is None:
            state = RunState.UNKNOWN
        elif R.MANIFEST_CASE_INCONCLUSIVE in findings.codes:
            state = RunState.INCONCLUSIVE
        elif R.MANIFEST_LEDGER_INCOMPLETE in findings.codes:
            state = RunState.PARTIAL
    ceiling = document.get("compute_ceiling")
    body: dict[str, Any] = {
        "schema_version": "1.0",
        "study": study,
        "evidence_class": (protocol or {}).get("class") or "unregistered",
        "run_state": state.value,
        "protocol": protocol,
        "article": article,
        "implementation": {
            "source_commit": package.source_commit,
            "source_modified": receipt.get("source_modified") is not False,
            "workflow_digest": _bare(receipt.get("workflow_sha256")),
            "scripts": [
                {"path": name.removeprefix("inputs/"), "digest": item.digest}
                for name, item in sorted(package.files.items())
                if name.startswith(folder) and _CODE.fullmatch(name)
            ],
            "command": f"python3 scripts/run_experiments.py --study {study}",
        },
        "package": {
            "path": package.path,
            "manifest_digest": package.manifest_digest,
            "receipt_digest": package.receipt_digest,
            "files": len(package.files),
            "bytes": package.size,
            "inputs": sum(1 for name in package.files if name.startswith("inputs/")),
        },
        "inputs": inputs,
        "toolchain": toolchain,
        "parameters": {
            "inclusion": text_or_none(inclusion.get("kind")),
            "planned_cases": inclusion.get("planned_cases"),
            "grid": exact(inclusion.get("grid")),
        },
        "seeds": seeds,
        "execution": {
            "run_id": text_or_none(receipt.get("run_id")),
            "attempt": text_or_none(receipt.get("attempt")),
            "event": text_or_none(receipt.get("event")),
            "actor": attempt.actor if attempt else text_or_none(receipt.get("actor")),
            "started_at": text_or_none(receipt.get("started_at")),
            "completed_at": text_or_none(receipt.get("completed_at")),
            "conclusion": attempt.conclusion if attempt else None,
            "attempts": [item.to_dict() for item in attempts],
        },
        "observation": {
            "path": result_name,
            "digest": observed.digest if observed else None,
            "controls": {str(k): v is True for k, v in sorted(verdicts.items())},
            "ledger": ledger.to_dict() if ledger else None,
        },
        "resources": exact(ceiling) if isinstance(ceiling, dict) else None,
        "rights_as_of": rights.as_of if rights else None,
        "policy_revision": rights.policy_revision if rights else None,
        "findings": findings.to_list(),
        "verdict": findings.verdict.value,
        "establishes_reproduction": False,
    }
    if provenance is not None:
        body["provenance"] = provenance
    if include_record_digests or include_provenance:
        body["execution"]["run_record_digest"] = run.digest if run else None
        body["observation"]["ledger_digest"] = ledger.digest if ledger else None
    manifest = body | {"manifest_digest": digest_object(KIND, body)}
    validate(manifest, CONTRACT)
    return manifest


def _bare(value: Any) -> str | None:
    return f"sha256:{value}" if isinstance(value, str) and HEX64.fullmatch(value) else None


def verify_manifest(data: Any) -> dict[str, Any]:
    """Check a stored manifest: contract, digest, and that its verdict follows its findings."""
    check_version(data)
    validate(data, CONTRACT)
    body: dict[str, Any] = {key: value for key, value in data.items() if key != "manifest_digest"}
    if digest_object(KIND, body) != data["manifest_digest"]:
        raise OcError(Reason.DIGEST_MISMATCH, "the manifest was changed", where="/manifest_digest")
    outcomes = {i["outcome"] for i in data["findings"] if i["required"]}
    want = next((o for o in (Outcome.FAIL, Outcome.UNKNOWN) if o in outcomes), Outcome.PASS)
    if data["verdict"] != (want if outcomes else Outcome.UNKNOWN):
        raise OcError(Reason.SCHEMA_INVALID, "the verdict does not follow", where="/verdict")
    return body | {"manifest_digest": data["manifest_digest"]}


def store_manifest(folder: Path, manifest: Mapping[str, Any]) -> Path:
    """Write a manifest under its own digest. An existing file is never replaced."""
    checked = verify_manifest(dict(manifest))
    target = folder / f"{checked['manifest_digest'].removeprefix('sha256:')}.json"
    data = pretty(checked).encode()
    try:
        with target.open("xb") as stream:
            stream.write(data)
    except FileExistsError:
        if target.read_bytes() != data:
            raise OcError(R.MANIFEST_EXISTS, "another file has this name") from None
    return target


def differences(left: Mapping[str, Any], right: Mapping[str, Any]) -> Sequence[str]:
    """Members in which two manifests differ, findings and digests aside."""
    skipped = {"findings", "manifest_digest", "verdict"}
    return [
        key
        for key in sorted(left.keys() | right.keys())
        if key not in skipped and canonical_bytes(left.get(key)) != canonical_bytes(right.get(key))
    ]
