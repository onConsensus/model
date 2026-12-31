"""Verify an evidence package against its manifest and receipt.

A package is `methodology/evidence/<commit>/` in the website: `manifest.json`
lists every other file, and `receipt.json` says which run produced the results
from which inputs. Everything is read and nothing is executed or extracted.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from oc.core.canonical import digest_bytes
from oc.core.errors import OcError, Reason
from oc.core.paths import safe_relpath
from oc.manifest.findings import Findings
from oc.manifest.reasons import ManifestReason as R
from oc.manifest.records import HEX40, EvidenceFiles, parse_object, sha256_ref


@dataclass(frozen=True, slots=True)
class PackageFile:
    digest: str
    size: int


@dataclass(frozen=True, slots=True)
class Package:
    """`files` holds what was observed on disk, not what the manifest promises."""

    path: str
    source_commit: str | None
    manifest_digest: str | None
    receipt_digest: str | None
    files: Mapping[str, PackageFile]
    receipt: Mapping[str, Any]
    findings: Findings

    def result(self, study: str) -> Mapping[str, Any] | None:
        found = [r for r in _results(self.receipt) if r.get("study") == study]
        return found[0] if len(found) == 1 else None

    @property
    def studies(self) -> tuple[str, ...]:
        return tuple(sorted(str(r.get("study")) for r in _results(self.receipt)))

    @property
    def size(self) -> int:
        return sum(item.size for item in self.files.values())


def _results(receipt: Mapping[str, Any]) -> list[dict[str, Any]]:
    results = receipt.get("results")
    if not isinstance(results, list):
        return []
    return [item for item in results if isinstance(item, dict)]


def _inventory(document: Mapping[str, Any], findings: Findings) -> dict[str, PackageFile]:
    listed: dict[str, PackageFile] = {}
    files = document.get("files")
    if not isinstance(files, dict) or not files:
        findings.fail("package-inventory", R.MANIFEST_RECORD_INVALID, "manifest.json")
        return listed
    spelled: dict[str, str] = {}
    for name, entry in sorted(files.items()):
        try:
            safe_relpath(name)
        except OcError:
            findings.fail("package-paths", R.MANIFEST_PATH_UNSAFE, name)
            continue
        # Two names that one filesystem can merge would hide a file from the check.
        folded = unicodedata.normalize("NFC", name).casefold()
        if spelled.setdefault(folded, name) != name:
            findings.fail("package-paths", R.MANIFEST_PATH_AMBIGUOUS, name)
        size = entry.get("bytes") if isinstance(entry, dict) else None
        if type(size) is not int or size < 0:
            findings.fail("package-inventory", R.MANIFEST_RECORD_INVALID, name)
            continue
        try:
            listed[name] = PackageFile(sha256_ref(entry.get("sha256"), name), size)
        except OcError as error:
            findings.refused("package-inventory", error, name)
    findings.settle("package-paths")
    return listed


def _observe(files: EvidenceFiles, path: str, findings: Findings) -> dict[str, PackageFile]:
    observed: dict[str, PackageFile] = {}
    try:
        names = files.below(path)
    except OcError as error:
        findings.refused("package-inventory", error)
        return observed
    for name in names:
        try:
            data = files.read(name)
        except OcError as error:
            findings.refused("package-integrity", error, name)
            continue
        observed[name.removeprefix(path + "/")] = PackageFile(digest_bytes(data), len(data))
    return observed


def _compare(
    listed: Mapping[str, PackageFile], observed: Mapping[str, PackageFile], findings: Findings
) -> None:
    for name in sorted(listed.keys() | observed.keys()):
        if name == "manifest.json":
            continue
        want, have = listed.get(name), observed.get(name)
        if have is None:
            findings.fail("package-inventory", R.MANIFEST_FILE_MISSING, name)
        elif want is None:
            findings.fail("package-inventory", R.MANIFEST_FILE_UNLISTED, name)
        elif have.size != want.size:
            findings.fail("package-integrity", R.MANIFEST_SIZE_MISMATCH, name)
        elif have.digest != want.digest:
            findings.fail("package-integrity", R.MANIFEST_DIGEST_MISMATCH, name)


def _check_receipt(package: Package) -> None:
    receipt, findings, observed = package.receipt, package.findings, package.files
    commit = package.source_commit
    named = package.path.rpartition("/")[2]
    if commit is None or commit != receipt.get("source_commit") or commit != named:
        findings.fail("package-source", R.MANIFEST_SOURCE_MISMATCH, package.path)
    elif receipt.get("source_modified") is not False:
        findings.fail("package-source", R.MANIFEST_SOURCE_MODIFIED, package.path)
    findings.settle("package-source")

    for field in ("runner_image", "runtimes", "go_dependencies"):
        if receipt.get(field) is not None and not isinstance(receipt[field], dict):
            findings.fail("package-records", R.MANIFEST_RECORD_INVALID, field)

    inputs = receipt.get("inputs")
    if not isinstance(inputs, dict) or not inputs:
        findings.fail("package-inputs", R.MANIFEST_RECORD_INVALID, "receipt.json")
        inputs = {}
    copies = {n.removeprefix("inputs/"): f for n, f in observed.items() if n.startswith("inputs/")}
    for name in sorted(inputs.keys() | copies.keys()):
        if name not in copies:
            findings.fail("package-inputs", R.MANIFEST_INPUT_MISSING, name)
        elif name not in inputs or copies[name].digest != f"sha256:{inputs[name]}":
            findings.fail("package-inputs", R.MANIFEST_INPUT_CHANGED, name)
    findings.settle("package-inputs")

    results = _results(receipt)
    named_results = {f"results/{entry.get('study')}.json" for entry in results}
    raw_results = receipt.get("results")
    if (
        not isinstance(raw_results, list)
        or not results
        or len(results) != len(raw_results)
        or len(named_results) != len(results)
    ):
        findings.fail("package-results", R.MANIFEST_RECORD_INVALID, "receipt.json")
    for entry in results:
        study = str(entry.get("study"))
        have = observed.get(f"results/{study}.json")
        if have is None or have.digest != f"sha256:{entry.get('result_sha256')}":
            findings.fail("package-results", R.MANIFEST_RESULT_MISMATCH, study)
        script = inputs.get(f"methodology/{study}/experiment.py")
        if script is not None and script != entry.get("script_sha256"):
            findings.fail("package-results", R.MANIFEST_SCRIPT_MISMATCH, study)
    for name in sorted(observed):
        if name.startswith("results/") and name not in named_results:
            findings.fail("package-results", R.MANIFEST_RESULT_UNLISTED, name)
    findings.settle("package-results")


def read_package(files: EvidenceFiles, path: str) -> Package:
    """Read and check one package. Problems are findings; only a missing package raises."""
    path = safe_relpath(path).as_posix()
    findings = Findings()
    observed = _observe(files, path, findings)
    if not observed and not findings.items:
        raise OcError(Reason.SOURCE_MISSING, "no such evidence package", where=path)

    documents: dict[str, dict[str, Any]] = {}
    for name in ("manifest.json", "receipt.json"):
        try:
            documents[name] = parse_object(files.read(f"{path}/{name}"), name)
        except OcError as error:
            findings.refused("package-records", error, name)
            documents[name] = {}
    findings.settle("package-records")

    commit = documents["manifest.json"].get("source_commit")
    listed = _inventory(documents["manifest.json"], findings)
    _compare(listed, observed, findings)
    findings.settle("package-inventory")
    findings.settle("package-integrity")
    package = Package(
        path=path,
        source_commit=commit if isinstance(commit, str) and HEX40.fullmatch(commit) else None,
        manifest_digest=observed["manifest.json"].digest if "manifest.json" in observed else None,
        receipt_digest=observed["receipt.json"].digest if "receipt.json" in observed else None,
        files=observed,
        receipt=documents["receipt.json"],
        findings=findings,
    )
    _check_receipt(package)
    return package
