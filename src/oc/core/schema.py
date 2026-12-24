"""A small JSON Schema 2020-12 validator for the contracts in `contracts/v1`.

It implements only the keywords listed in KEYWORDS and refuses a schema that
uses any other, so a constraint can never be silently ignored. The test suite
compares its verdicts with the pinned `jsonschema` package.
"""

from __future__ import annotations

import posixpath
import re
from functools import cache
from pathlib import Path
from typing import Any

from oc.core.canonical import canonical_bytes, load_file
from oc.core.errors import OcError, Reason

ID_BASE = "https://onconsensus.com/contracts/"
KEYWORDS = frozenset(
    "$schema $id $defs $ref $comment title description type properties required "
    "additionalProperties enum const pattern minLength maxLength minimum maximum "
    "items minItems maxItems uniqueItems".split()
)
_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "integer": (int,),
    "boolean": (bool,),
    "null": (type(None),),
}


def contracts_root() -> Path:
    here = Path(__file__).resolve()
    for candidate in (here.parents[3] / "contracts", here.parents[1] / "_contracts"):
        if (candidate / "v1" / "core").is_dir():
            return candidate
    raise OcError(Reason.UNKNOWN_CONTRACT, "contracts directory not found")


@cache
def load_schema(name: str) -> dict[str, Any]:
    """Load `v1/<area>/<contract>.schema.json` by its path below `contracts/`."""
    if not re.fullmatch(r"v[0-9]+/[a-z_]+/[a-z_]+\.schema\.json", name):
        raise OcError(Reason.UNKNOWN_CONTRACT, "not a contract name")
    path = contracts_root() / name
    if not path.is_file():
        raise OcError(Reason.UNKNOWN_CONTRACT, "no such contract", where=name)
    schema = load_file(path)
    if not isinstance(schema, dict) or schema.get("$id") != ID_BASE + name:
        raise OcError(Reason.UNKNOWN_CONTRACT, "$id does not match the file path", where=name)
    _check_keywords(schema, name)
    return schema


def list_contracts() -> list[str]:
    root = contracts_root()
    return sorted(p.relative_to(root).as_posix() for p in root.glob("v*/*/*.schema.json"))


def _check_keywords(schema: Any, where: str) -> None:
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise OcError(Reason.UNKNOWN_CONTRACT, "schema is not an object", where=where)
    if unknown := schema.keys() - KEYWORDS:
        raise OcError(
            Reason.UNKNOWN_CONTRACT, f"unsupported keyword {sorted(unknown)[0]}", where=where
        )
    for keyword in ("properties", "$defs"):
        for key, item in schema.get(keyword, {}).items():
            _check_keywords(item, f"{where}/{keyword}/{key}")
    for keyword in ("items", "additionalProperties"):
        if keyword in schema:
            _check_keywords(schema[keyword], f"{where}/{keyword}")


@cache
def _regex(pattern: str) -> re.Pattern[str]:
    # `$` in Python also matches before a final newline; JSON Schema's does not.
    return re.compile(re.sub(r"(?<!\\)\$", r"\\Z", pattern), re.ASCII)


def _resolve(ref: str, name: str) -> tuple[dict[str, Any], str]:
    file, _, pointer = ref.partition("#")
    if file:
        name = posixpath.normpath(posixpath.join(posixpath.dirname(name), file))
    node: Any = load_schema(name)
    for part in pointer.split("/")[1:]:
        if not isinstance(node, dict) or part not in node:
            raise OcError(Reason.UNKNOWN_CONTRACT, "unresolved $ref", where=name)
        node = node[part]
    return node, name


def _fail(where: str, detail: str) -> None:
    raise OcError(Reason.SCHEMA_INVALID, detail, where=where or "/")


def _same(left: Any, right: Any) -> bool:
    return canonical_bytes(left) == canonical_bytes(right)


def _validate(value: Any, schema: Any, name: str, where: str) -> None:
    if schema is True:
        return
    if schema is False:
        _fail(where, "unexpected member")
    if "$ref" in schema:
        target, target_name = _resolve(schema["$ref"], name)
        _validate(value, target, target_name, where)

    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        allowed = tuple(t for n in names for t in _TYPES[n])
        # bool is a subclass of int in Python but not in JSON.
        if not isinstance(value, allowed) or (isinstance(value, bool) and bool not in allowed):
            _fail(where, "expected " + " or ".join(names))
    if "const" in schema and not _same(value, schema["const"]):
        _fail(where, "not the required value")
    if "enum" in schema and not any(_same(value, option) for option in schema["enum"]):
        _fail(where, "not one of the allowed values")

    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            _fail(where, "too short")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            _fail(where, "too long")
        if "pattern" in schema and not _regex(schema["pattern"]).search(value):
            _fail(where, "does not match the required pattern")
    elif isinstance(value, int) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            _fail(where, "below the minimum")
        if "maximum" in schema and value > schema["maximum"]:
            _fail(where, "above the maximum")
    elif isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            _fail(where, "too few items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            _fail(where, "too many items")
        if schema.get("uniqueItems"):
            seen = {canonical_bytes(item) for item in value}
            if len(seen) != len(value):
                _fail(where, "items are not unique")
        if "items" in schema:
            for index, item in enumerate(value):
                _validate(item, schema["items"], name, f"{where}/{index}")
    elif isinstance(value, dict):
        for key in schema.get("required", ()):
            if key not in value:
                _fail(where, f"missing required member {key}")
        properties = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for key in sorted(value):
            if key in properties:
                _validate(value[key], properties[key], name, f"{where}/{key}")
            elif extra is False:
                _fail(where, "unexpected member")
            else:
                _validate(value[key], extra, name, f"{where}/{key}")


def validate(value: Any, name: str) -> None:
    """Raise SCHEMA_INVALID at the first violation, or return."""
    _validate(value, load_schema(name), name, "")
