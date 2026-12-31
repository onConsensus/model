"""`oc statistics`: assess counts, adjust a family of tests, check splits."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.errors import OcError
from oc.core.extensions import Command
from oc.core.schema import validate
from oc.statistics.analysis import assess, family_report
from oc.statistics.leakage import leakage
from oc.statistics.reasons import StatisticsReason as R
from oc.statistics.registration import rule_commitment

ACTIONS = {
    "assess": (assess, "estimate an effect and apply its registered rule"),
    "family": (family_report, "adjust a family of p-values"),
    "leakage": (leakage, "count cases shared between splits"),
}


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    for name, (_, text) in ACTIONS.items():
        action = actions.add_parser(name, help=text)
        action.add_argument("file", type=Path)
        if name == "assess":
            action.add_argument(
                "--plan", type=Path, help="check the rule against this immutable plan"
            )
            action.add_argument(
                "--registrations", type=Path, help="registration and first-result records"
            )
    actions.add_parser(
        "rule-digest", help="digest a proposed rule and analysis scope"
    ).add_argument("file", type=Path)


def _run(args: argparse.Namespace) -> int:
    """0 for a sound analysis, whatever it found."""
    data = load_file(args.file)
    if args.action == "rule-digest":
        emit({"rule_commitment": rule_commitment(data)})
        return OK
    if args.action == "assess" and (args.plan is not None or args.registrations is not None):
        if args.plan is None:
            raise OcError(R.STATISTICS_PLAN_UNVERIFIED, "--registrations needs --plan")
        registrations = []
        if args.registrations is not None:
            recorded = load_file(args.registrations)
            validate(recorded, "v1/design/registrations.schema.json")
            registrations = recorded["records"]
        report = assess(data, plan=load_file(args.plan), registrations=registrations)
    else:
        report = ACTIONS[args.action][0](data)
    emit(report)
    return {"PASS": OK, "FAIL": REFUSED}.get(report["verdict"], NO_DECISION)


COMMANDS = (Command("statistics", "assess counts, tests and splits", _configure, _run),)
