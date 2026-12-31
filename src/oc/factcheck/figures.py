"""Compare the labels inside a vector figure with what they should say."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any
from xml.etree import ElementTree  # noqa: S405 - declarations are refused first

from oc.core.contracts import Outcome
from oc.factcheck.compare import Finding
from oc.factcheck.facts import one_unit
from oc.factcheck.reasons import FactcheckReason as R


def labels(data: bytes) -> tuple[str, ...] | None:
    """Every text in an SVG, or None when the image is not readable as one."""
    try:
        # XML parsers also support other encodings. Validate the same decoded
        # input that is scanned for declarations before passing it on.
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if "\x00" in text or re.search(r"<!(?:DOCTYPE|ENTITY)", text, re.IGNORECASE):
        return None
    try:
        root = ElementTree.fromstring(text)  # noqa: S314 - see above
    except (ElementTree.ParseError, ValueError):
        return None
    if root.tag.rsplit("}", 1)[-1] != "svg":
        return None
    found = (" ".join("".join(node.itertext()).split()) for node in root.iter()
             if node.tag.endswith("}text") or node.tag == "text")  # fmt: skip
    return tuple(text for text in found if text)


def _split(label: str) -> tuple[str, str]:
    match = re.fullmatch(r"(.*?)\s*(?:\(([^()]+)\))?", label)
    return (match[1].lower(), one_unit(match[2] or "")) if match else (label.lower(), "")


def compare_figure(data: bytes, expected: Mapping[str, Any], cells: set[str]) -> Iterator[Finding]:
    """Axes with their units, legend entries, and the legend against the data table."""
    present = labels(data)
    if present is None:
        yield Finding("figure", Outcome.UNKNOWN, R.FACTCHECK_FIGURE_UNREADABLE.value)
        return
    units: dict[str, set[str]] = {}
    for label in present:
        name, unit = _split(label)
        units.setdefault(name, set()).add(unit)
    for axis in expected["axes"]:
        found, unit = units.get(axis["label"].lower()), one_unit(axis["unit"] or "")
        said = f"{axis['label']} ({axis['unit']})" if axis["unit"] else axis["label"]
        if found is None:
            yield Finding("axis", Outcome.FAIL, R.FACTCHECK_LABEL_DIFFERS.value, said, "")
        elif found != {unit}:
            yield Finding("axis", Outcome.FAIL, R.FACTCHECK_UNIT_DIFFERS.value, said,
                          ", ".join(sorted(found)))  # fmt: skip
        else:
            yield Finding("axis", Outcome.PASS, None, said, said)
    for entry in expected["legend"]:
        drawn, listed = entry in present, not cells or entry.lower() in cells
        ok = drawn and listed
        yield Finding(
            "legend",
            Outcome.PASS if ok else Outcome.FAIL,
            None if ok else R.FACTCHECK_LABEL_DIFFERS.value,
            entry,
            entry if ok else "not in the data table" if drawn else "not in the figure",
        )
