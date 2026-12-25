"""Registration of the recovery area."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.extensions import Command, Extension, Tool
from oc.core.paths import read_below
from oc.recovery.reasons import RecoveryReason
from oc.recovery.reconcile import dry_run, receipt
from oc.recovery.register import TABS, check_batch, discover
from oc.recovery.state import PrivateState
from oc.review.ledger import ReviewLedger

_EXIT = {"DRY_RUN": OK, "PENDING_REGISTER_LOOKUP": NO_DECISION, "REJECTED": REFUSED}


def _shared(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--profile", type=Path, help="private description of the register")
    parser.add_argument("--reviews", type=Path, help="ledger holding the custodian's confirmation")
    parser.add_argument("--as-of", required=True)


def _context(args: argparse.Namespace) -> tuple[Any, ReviewLedger | None]:
    profile = load_file(args.profile) if args.profile else None
    return profile, ReviewLedger(load_file(args.reviews)) if args.reviews else None


def _configure_recover(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("export", type=Path, help="directory holding batch.json and its sheets")
    parser.add_argument(
        "--state", type=Path, help="private directory for full reports, outside any checkout"
    )
    _shared(parser)


def _run_recover(args: argparse.Namespace) -> int:
    profile, reviews = _context(args)
    batch = check_batch(load_file(args.export / "batch.json"))
    tables = {
        tab: read_below(args.export, batch[tab]["path"]) for tab in TABS if batch[tab] is not None
    }
    if args.state is None:
        report = dry_run(batch, tables, profile, reviews, args.as_of)
    else:
        state = PrivateState(args.state)
        with state.lock():
            report = dry_run(batch, tables, profile, reviews, args.as_of, state.reports())
            state.save(report)
    emit(receipt(report))  # only the part that names no record reaches the terminal
    return _EXIT[report["status"]]


def _configure_register(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("batches", type=Path, nargs="+", help="batch.json of each export found")
    _shared(parser)


def _run_register(args: argparse.Namespace) -> int:
    profile, reviews = _context(args)
    result = discover(profile, [load_file(path) for path in args.batches], reviews, args.as_of)
    emit(result.to_dict())
    return NO_DECISION if result.found is None else OK


EXTENSION = Extension(
    area="recovery",
    tools=(Tool("recovery.dry_run", "scratch", "Reconcile a register export without writing"),),
    commands=(
        Command("recover", "dry-run a register export", _configure_recover, _run_recover),
        Command(
            "register", "check which export is the register", _configure_register, _run_register
        ),
    ),
    reasons=RecoveryReason,
    issues=(3,),
)
