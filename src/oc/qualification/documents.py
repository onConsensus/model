"""Validation and digests shared by the qualification documents."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from oc.core.canonical import digest_object, load_file
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.qualification.reasons import QualificationReason as R


def load_document(data: Any, name: str) -> Any:
    check_version(data)
    validate(data, f"v1/qualification/{name}.schema.json")
    return data


def seal(name: str, body: Mapping[str, Any]) -> dict[str, Any]:
    data = dict(body) | {f"{name}_digest": digest_object(f"qualification_{name}", dict(body))}
    load_document(data, name)
    return data


def check_seal(name: str, data: Any) -> Any:
    load_document(data, name)
    body = {key: value for key, value in data.items() if key != f"{name}_digest"}
    if digest_object(f"qualification_{name}", body) != data[f"{name}_digest"]:
        raise OcError(R.QUALIFICATION_DOCUMENT_INVALID, f"the {name} was changed")
    return data


def suite_plan() -> dict[str, Any]:
    data = load_file(Path(__file__).resolve().parent / "suite_plan.json")
    load_document(data, "suite_plan")
    return dict(data)


def plan_digest(plan: Mapping[str, Any]) -> str:
    return digest_object("qualification_suite_plan", dict(plan))
