"""`oc design`: review a plan, freeze its cases and account for their outcomes."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.extensions import Command
from oc.core.paths import read_below
from oc.core.schema import validate
from oc.design.cases import account, case_ledger, check_ledger, load_plan, recorded_outcomes
from oc.design.protocol import read_protocol
from oc.design.review import amend, checklist, review
from oc.manifest.reasons import ManifestReason as R
from oc.manifest.runs import read_ledger

_DAMAGE = (R.MANIFEST_LEDGER_INTERRUPTED, R.MANIFEST_LEDGER_INVALID)
EXIT = {"PASS": OK, "FAIL": REFUSED, "UNKNOWN": NO_DECISION}


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    for name, text in (
        ("review", "apply the design rules to a plan"),
        ("cases", "write the planned case ledger"),
        ("checklist", "list what is left before a run; starts nothing"),
        ("diff", "compare a plan with its predecessor"),
    ):
        action = actions.add_parser(name, help=text)
        if name == "diff":
            action.add_argument("before", type=Path)
        action.add_argument("plan", type=Path)
        if name != "cases":
            action.add_argument("--registrations", type=Path, help="registration records")
    accounting = actions.add_parser("account", help="settle every planned case")
    accounting.add_argument("ledger", type=Path, help="planned case ledger")
    accounting.add_argument("outcomes", type=Path, help="outcomes, or a recorded .jsonl ledger")
    protocol = actions.add_parser("protocol", help="read a registered website protocol")
    protocol.add_argument("root", type=Path)
    protocol.add_argument("path")


def _records(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    data = load_file(path)
    validate(data, "v1/design/registrations.schema.json")
    records: list[dict[str, Any]] = data["records"]
    return records


def _run(args: argparse.Namespace) -> int:
    if args.action == "protocol":
        view = read_protocol(read_below(args.root, args.path), args.path)
        emit(view)
        return EXIT[view["verdict"]]
    if args.action == "account":
        ledger = check_ledger(load_file(args.ledger))
        if args.outcomes.suffix == ".jsonl":
            recorded = read_ledger(args.outcomes.read_bytes(), args.outcomes.name)
            # Failed and missing cases are settled below; a damaged file is a problem of its own.
            damage = [i for i in recorded.findings.items if i.code in _DAMAGE]
            report = account(ledger, recorded_outcomes(recorded), damage)
        else:
            outcomes = load_file(args.outcomes)
            validate(outcomes, "v1/design/outcomes.schema.json")
            report = account(ledger, outcomes["rows"])
        emit(report)
        return EXIT[report["verdict"]]
    plan = load_plan(load_file(args.plan))
    if args.action == "cases":
        emit(case_ledger(plan))
        return OK
    records = _records(args.registrations)
    if args.action == "checklist":
        result = checklist(plan, records)
        emit(result)
        return OK if result["ready_for_owner"] else NO_DECISION
    if args.action == "diff":
        report = amend(load_plan(load_file(args.before)), plan, records)
    else:
        report = review(plan, records)
    emit(report)
    return EXIT[report["verdict"]]


COMMANDS = (Command("design", "review study plans and account for cases", _configure, _run),)
