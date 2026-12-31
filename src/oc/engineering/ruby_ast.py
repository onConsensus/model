"""Optional Ruby declaration indexing through the standard Ripper parser."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from typing import Any

from oc.core.errors import OcError
from oc.engineering.reasons import EngineeringReason as R
from oc.engineering.scan import MAX_TEXT, Symbol

_PARSE = "tree = Ripper.sexp(STDIN.read); abort unless tree; STDOUT.write(JSON.generate(tree))"
_DECLARATIONS = {"class": 1, "module": 1, "def": 1, "defs": 3}


def _token(node: Any) -> tuple[str, int] | None:
    if not isinstance(node, list) or not node:
        return None
    if (
        len(node) == 3
        and node[0] in ("@ident", "@const", "@op", "@kw")
        and isinstance(node[1], str)
        and isinstance(node[2], list)
        and node[2]
        and type(node[2][0]) is int
        and node[2][0] > 0
    ):
        return node[1], node[2][0]
    return next((token for item in reversed(node) if (token := _token(item)) is not None), None)


def recorded_symbols(path: str, tree: Any) -> Iterator[Symbol]:
    """Project declaration names and token lines from a Ripper S-expression."""
    if not isinstance(tree, list) or len(tree) != 2 or tree[0] != "program":
        raise OcError(R.ENGINEERING_RUBY_AST_UNAVAILABLE, "Ripper did not return a program tree")
    pending = [tree]
    while pending:
        node = pending.pop()
        if not node:
            continue
        kind = node[0]
        if isinstance(kind, str) and (index := _DECLARATIONS.get(kind)) is not None:
            token = _token(node[index]) if len(node) > index else None
            if token is not None:
                name, line = token
                if kind == "defs" and (receiver := _token(node[1])) is not None:
                    name = f"{receiver[0]}.{name}"
                yield Symbol(path, name, "def" if kind == "defs" else kind, line)
        pending.extend(item for item in reversed(node) if isinstance(item, list))


def parse_symbols(path: str, source: bytes) -> tuple[Symbol, ...]:
    """Run only the stdlib parser. Repository bytes go to stdin as syntax data."""
    if len(source) > MAX_TEXT:
        raise OcError(
            R.ENGINEERING_RUBY_AST_UNAVAILABLE, "the Ruby source exceeds the parser limit"
        )
    args = ["ruby", "--disable-gems", "-EUTF-8:UTF-8", "-rripper", "-rjson", "-e", _PARSE]
    env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C"}
    try:
        done = subprocess.run(  # noqa: S603 - fixed parser, source is never interpolated into code
            args, env=env, input=source, capture_output=True, timeout=10, check=False
        )
        if done.returncode == 0:
            return tuple(recorded_symbols(path, json.loads(done.stdout)))
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        pass
    raise OcError(R.ENGINEERING_RUBY_AST_UNAVAILABLE, "Ruby Ripper could not parse the source")
