"""Extension points.

An area `oc.<area>` takes part by defining `EXTENSION = Extension(...)` in
`src/oc/<area>/extension.py`. Nothing else is edited: tools, reason codes and
CLI commands are discovered from there in name order. A broken extension stops
the program; it is never skipped, since that could remove a check unnoticed.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import pkgutil
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache

import oc
from oc.core.errors import REASON_PATTERN, OcError, Reason

EFFECTS = frozenset({"read", "scratch", "propose"})


@dataclass(frozen=True, slots=True)
class Tool:
    """A named capability a task may request.

    `read` changes nothing, `scratch` writes only to disposable storage and
    `propose` returns a change for a person to apply. There is no effect for
    publishing, merging, spending or approving.
    """

    name: str
    effect: str
    summary: str


@dataclass(frozen=True, slots=True)
class Command:
    """`run` returns the process exit code; see `oc.core.cli` for the meanings."""

    name: str
    help: str
    configure: Callable[[argparse.ArgumentParser], None]
    run: Callable[[argparse.Namespace], int]


@dataclass(frozen=True, slots=True)
class Extension:
    area: str
    tools: tuple[Tool, ...] = ()
    commands: tuple[Command, ...] = ()
    reasons: type[StrEnum] | None = None
    issues: tuple[int, ...] = field(default=())


def _invalid(area: str, detail: str) -> OcError:
    return OcError(Reason.EXTENSION_INVALID, detail, where=area)


def _check(area: str, extension: object) -> Extension:
    if not isinstance(extension, Extension) or extension.area != area:
        raise _invalid(area, "EXTENSION is missing or names another area")
    for tool in extension.tools:
        if tool.effect not in EFFECTS or not re.fullmatch(r"[a-z][a-z0-9._-]*", tool.name):
            raise _invalid(area, "a tool has an invalid name or effect")
    if extension.reasons is not None:
        prefix = area.upper() + "_"
        for reason in extension.reasons:
            valid = REASON_PATTERN.fullmatch(reason.value) and reason.value.startswith(prefix)
            if not valid or reason.name != reason.value:
                raise _invalid(area, f"reason codes must be NAME = 'NAME' and start with {prefix}")
    return extension


@cache
def extensions() -> tuple[Extension, ...]:
    found: list[Extension] = []
    for module in sorted(pkgutil.iter_modules(oc.__path__), key=lambda item: item.name):
        name = f"oc.{module.name}.extension"
        if not module.ispkg or importlib.util.find_spec(name) is None:
            continue
        found.append(_check(module.name, getattr(importlib.import_module(name), "EXTENSION", None)))
    for label, names in (
        ("tool", [t.name for e in found for t in e.tools]),
        ("command", [c.name for e in found for c in e.commands]),
    ):
        if len(set(names)) != len(names):
            raise _invalid("oc", f"two areas register the same {label}")
    return tuple(found)


def known_tools() -> dict[str, Tool]:
    return {tool.name: tool for extension in extensions() for tool in extension.tools}
