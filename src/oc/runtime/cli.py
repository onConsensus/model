"""`oc capacity`."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.errors import OcError
from oc.core.extensions import Command
from oc.runtime.adapters import ADAPTERS
from oc.runtime.artifacts import verify_files
from oc.runtime.capacity import plan_capacity, summarize
from oc.runtime.reasons import RuntimeReason as R

CANDIDATES = Path(__file__).with_name("candidates.json")


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    plan = actions.add_parser("plan", help="print the dry-run matrix")
    plan.add_argument("--candidates", type=Path, default=CANDIDATES)
    report = actions.add_parser("report", help="summarize samples against a plan")
    report.add_argument("plan", type=Path)
    report.add_argument("samples", type=Path, help="JSON array of samples")
    verify = actions.add_parser("verify-artifact", help="check local model files")
    verify.add_argument("record", type=Path)
    verify.add_argument("directory", type=Path)
    verify.add_argument("--card", type=Path, help="also require a matching router model card")
    actions.add_parser("runtimes", help="say which runtimes are installed")


def _run(args: argparse.Namespace) -> int:
    if args.action == "plan":
        emit(plan_capacity(load_file(args.candidates)))
    elif args.action == "report":
        report = summarize(load_file(args.plan), load_file(args.samples))
        emit(report)
        return NO_DECISION if report["missing_cells"] else OK
    elif args.action == "verify-artifact":
        card = load_file(args.card) if args.card else None
        if args.card and card is None:
            raise OcError(R.RUNTIME_ARTIFACT_INVALID, "a model card was requested but missing")
        emit(
            {
                "digest": verify_files(args.directory, load_file(args.record), card=card),
                "valid": True,
            }
        )
    else:
        emit({adapter.id: adapter.available() for adapter in ADAPTERS})
    return OK


COMMANDS = (Command("capacity", "plan and summarize model measurements", _configure, _run),)
