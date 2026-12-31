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
FORMATS = {"fake": "fake", "llama.cpp": "gguf", "mlx-lm": "mlx", "vllm": "safetensors"}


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
        suffix = safe_relpath(path).suffix.lower()
        plain_license = path == record["license"]["path"] and not suffix
        if suffix not in DATA_SUFFIXES and not plain_license:
            raise OcError(R.RUNTIME_ARTIFACT_INVALID, "a listed file may contain code", where=path)
    needed = WEIGHTS.get(record["format"])
    if needed and not any(path.lower().endswith(needed) for path in paths):
        raise OcError(R.RUNTIME_ARTIFACT_INVALID, "the weights are missing")
    return digest_object("model_artifact", record)


def _check_card(record: Any, card: Any, digest: str) -> None:
    check_version(card)
    validate(card, "v1/router/model_card.schema.json")
    files = {item["path"]: item["digest"] for item in record["files"]}
    artifact = {
        "repository": record["source"]["repository"],
        "revision": record["source"]["revision"],
        "digest": digest,
        "tokenizer_revision": record["tokenizer"]["revision"],
        "template_digest": files[record["template"]["path"]],
    }
    license_record = {
        "id": record["license"]["id"],
        "text_digest": files[record["license"]["path"]],
    }
    if (
        card["hosting"] != "local"
        or card["card_id"] != record["card_id"]
        or FORMATS.get(card["runtime"]) != record["format"]
        or card["artifact"] != artifact
        or card["quantization"] != record["quantization"]
        or card["license"] != license_record
    ):
        raise OcError(R.RUNTIME_ARTIFACT_INVALID, "the artifact does not match the model card")


def verify_files(directory: Path, record: Any, *, card: Any = None) -> str:
    """Check the exact files and optionally their binding to a router card."""
    digest = check_record(record)
    if card is not None:
        _check_card(record, card, digest)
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
