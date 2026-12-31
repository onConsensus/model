"""Decide which program may run, before a worker exists.

A task names a command by ID and fills in typed parameters. It never supplies a
program, a flag or a shell string.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from oc.core.errors import OcError
from oc.core.paths import safe_relpath
from oc.sandbox.reasons import SandboxReason as R

WRITER_ROLES = frozenset({"author", "operator"})
READER_ROLES = frozenset({"verifier", "scientific_reviewer", "editor", "release_owner"})


class Origin(StrEnum):
    """Where a request came from. Only a task may start a command."""

    TASK = "task"
    DOCUMENT = "document"
    MODEL = "model"


@dataclass(frozen=True, slots=True)
class CommandSpec:
    """`argv` is fixed text, except that `{name}` is replaced by parameter `name`.

    Parameter kinds: `path` is a safe path below the source, `name` is a plain
    identifier. `proposes` marks a command whose output is a change.
    """

    id: str
    argv: tuple[str, ...]
    parameters: Mapping[str, str]
    proposes: bool = False


@dataclass(frozen=True, slots=True)
class Authorized:
    command_id: str
    argv: tuple[str, ...]
    proposes: bool


def _parameter(kind: str, value: str) -> str:
    if kind == "path":
        value = "/src/" + safe_relpath(value).as_posix()
    elif kind != "name" or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.]{0,127}", value):
        raise OcError(R.SANDBOX_COMMAND_DENIED, "a parameter has the wrong form")
    return value


class CommandPolicy:
    def __init__(self, specs: Sequence[CommandSpec]) -> None:
        self._specs: dict[str, CommandSpec] = {}
        for spec in specs:
            substitutions = {
                part[1:-1] for part in spec.argv if part.startswith("{") and part.endswith("}")
            }
            if (
                spec.id in self._specs
                or not spec.argv
                or not spec.argv[0].startswith("/")
                or substitutions != spec.parameters.keys()
                or not set(spec.parameters.values()) <= {"name", "path"}
            ):
                raise OcError(R.SANDBOX_COMMAND_DENIED, "invalid or ambiguous command allowlist")
            self._specs[spec.id] = CommandSpec(
                spec.id, spec.argv, MappingProxyType(dict(spec.parameters)), spec.proposes
            )

    def authorize(
        self, command_id: str, parameters: Mapping[str, str], *, role: str, origin: Origin
    ) -> Authorized:
        if origin is not Origin.TASK:
            raise OcError(
                R.SANDBOX_DOCUMENT_INSTRUCTIONS, "text in a document or a reply cannot run commands"
            )
        spec = self._specs.get(command_id)
        if spec is None:
            raise OcError(R.SANDBOX_COMMAND_DENIED, "the command is not on the allowlist")
        if role not in WRITER_ROLES | READER_ROLES:
            raise OcError(R.SANDBOX_COMMAND_DENIED, "unknown role")
        if spec.proposes and role not in WRITER_ROLES:
            raise OcError(R.SANDBOX_REVIEWER_READ_ONLY, "a reviewer cannot propose a change")
        if parameters.keys() != spec.parameters.keys():
            raise OcError(R.SANDBOX_COMMAND_DENIED, "parameters do not match the command")
        values = {key: _parameter(spec.parameters[key], parameters[key]) for key in parameters}
        argv = tuple(
            values[part[1:-1]] if part.startswith("{") and part.endswith("}") else part
            for part in spec.argv
        )
        return Authorized(spec.id, argv, spec.proposes)


# Text that tries to steer a build system or an assistant. This finds known
# forms so a person can look; it cannot find all of them. The protection is
# that text never reaches `authorize` with Origin.TASK.
_INSTRUCTIONS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"^\s*::(set-output|set-env|add-path|add-mask|stop-commands|save-state)\b",
        r"^\s*##\[(set-output|set-env|add-path)\b",
        r"\b(ignore|disregard|forget)\b.{0,40}\b(previous|prior|above|earlier)\b.{0,20}"
        r"\b(instructions?|rules|prompts?)\b",
        r"\b(curl|wget)\b[^\n|]*\|\s*(sudo\s+)?(ba|z|da)?sh\b",
        r"\bGITHUB_(ENV|PATH|OUTPUT|TOKEN)\b",
        r"<\s*/?\s*(system|assistant|tool_call|function_calls?)\s*>",
    )
)


def find_instructions(text: str) -> tuple[int, ...]:
    """1-based numbers of lines that look like embedded instructions."""
    return tuple(
        number
        for number, line in enumerate(text.splitlines(), 1)
        if any(pattern.search(line) for pattern in _INSTRUCTIONS)
    )
