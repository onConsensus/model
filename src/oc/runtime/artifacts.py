"""Check model files against a record before any runtime opens them."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.paths import path_has_link, safe_relpath
from oc.core.schema import validate
from oc.runtime.reasons import RuntimeReason as R

# Formats that hold data only. Pickled weights (.bin, .pt, .pth) and Python
# files run code when they are loaded, so a record that lists one is refused.
DATA_SUFFIXES = frozenset({".gguf", ".jinja", ".json", ".md", ".model", ".safetensors", ".txt"})
WEIGHTS = {"gguf": ".gguf", "mlx": ".safetensors", "safetensors": ".safetensors"}


def check_record(record: Any) -> str:
    """Validate an artifact record and return its digest."""
    check_version(record)
    validate(record, "v1/runtime/artifact.schema.json")
    paths = [item["path"] for item in record["files"]]
    if len(set(paths)) != len(paths):
        raise OcError(R.RUNTIME_ARTIFACT_INVALID, "a file is listed twice")
    named = {*record["tokenizer"]["files"], record["template"]["path"], record["license"]["path"]}
    if named - set(paths):
        raise OcError(
            R.RUNTIME_ARTIFACT_INVALID, "the tokenizer, template and licence must be listed files"
        )
    for path in paths:
        suffix = Path(path).suffix.lower()
        if suffix not in DATA_SUFFIXES and path != record["license"]["path"]:
            raise OcError(R.RUNTIME_ARTIFACT_INVALID, "a listed file may contain code", where=path)
    needed = WEIGHTS.get(record["format"])
    if needed and not any(path.lower().endswith(needed) for path in paths):
        raise OcError(R.RUNTIME_ARTIFACT_INVALID, "the weights are missing")
    return digest_object("model_artifact", record)


def verify_files(directory: Path, record: Any) -> str:
    """Check that `directory` holds exactly the recorded files."""
    digest = check_record(record)
    present = {
        path.relative_to(directory).as_posix()
        for path in directory.rglob("*")
        if path.is_symlink() or not path.is_dir()
    }
    if present != {item["path"] for item in record["files"]}:
        raise OcError(R.RUNTIME_ARTIFACT_INVALID, "files are missing or were added")
    for item in record["files"]:
        path = directory / safe_relpath(item["path"])
        if path_has_link(directory, Path(item["path"]).parts) or not path.is_file():
            raise OcError(R.RUNTIME_ARTIFACT_INVALID, "not a regular file", where=item["path"])
        with path.open("rb") as stream:  # weights are large, so hash them in pieces
            actual = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
        if path.stat().st_size != item["size"] or actual != item["digest"]:
            raise OcError(R.RUNTIME_ARTIFACT_INVALID, "a file has changed", where=item["path"])
    return digest
