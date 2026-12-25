"""`oc statistics`: assess counts, adjust a family of tests, check splits."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.extensions import Command
from oc.statistics.analysis import assess, family_report
from oc.statistics.leakage import leakage

ACTIONS = {
    "assess": (assess, "estimate an effect and apply its registered rule"),
    "family": (family_report, "adjust a family of p-values"),
    "leakage": (leakage, "count cases shared between splits"),
}


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    for name, (_, text) in ACTIONS.items():
        actions.add_parser(name, help=text).add_argument("file", type=Path)


def _run(args: argparse.Namespace) -> int:
    """0 for a sound analysis, whatever it found."""
    report = ACTIONS[args.action][0](load_file(args.file))
    emit(report)
    return {"PASS": OK, "FAIL": REFUSED}.get(report["verdict"], NO_DECISION)


COMMANDS = (Command("statistics", "assess counts, tests and splits", _configure, _run),)
