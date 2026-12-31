"""Registration of the recovery area."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from oc.core.canonical import load_file, loads
from oc.core.cli import NO_DECISION, OK, REFUSED, emit
from oc.core.errors import OcError
from oc.core.extensions import Command, Extension, Tool
from oc.core.paths import read_below
from oc.recovery.assessment import coverage
from oc.recovery.reasons import RecoveryReason
from oc.recovery.reconcile import dry_run, receipt, verify_sheets
from oc.recovery.register import (
    TABS,
    check_batch,
    check_profile,
    discover,
    identity_faults,
    is_confirmed,
)
from oc.recovery.state import PrivateState
from oc.review.ledger import ReviewLedger

_EXIT = {"DRY_RUN": OK, "PENDING_REGISTER_LOOKUP": NO_DECISION, "REJECTED": REFUSED}


def _shared(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--profile", type=Path, help="private description of the register")
    parser.add_argument("--reviews", type=Path, help="ledger holding the custodian's confirmation")
    parser.add_argument("--as-of", required=True)


def _context(args: argparse.Namespace) -> tuple[Any, ReviewLedger | None]:
    profile = check_profile(load_file(args.profile)) if args.profile else None
    return profile, ReviewLedger(load_file(args.reviews)) if args.reviews else None


def _configure_recover(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("export", type=Path, help="directory holding batch.json and its sheets")
    parser.add_argument(
        "--state", type=Path, help="private directory for full reports, outside any checkout"
    )
    parser.add_argument(
        "--previous-profile", type=Path, help="confirmed prior schema for a field-mapped comparison"
    )
    parser.add_argument(
        "--plan", action="store_true", help="plan changes against the last eligible export"
    )
    parser.add_argument(
        "--coverage", action="store_true", help="include aggregate coverage and quarantine counts"
    )
    _shared(parser)


def _load_batch(path: Path) -> dict[str, Any]:
    return check_batch(loads(read_below(path.parent, path.name)))


def _load_tables(root: Path, batch: dict[str, Any]) -> dict[str, bytes]:
    tables = {}
    for tab in TABS:
        if batch[tab] is not None:
            try:
                tables[tab] = read_below(root, batch[tab]["path"])
            except OcError as error:
                raise OcError(error.code, "could not read declared sheet", where=tab) from None
    return tables


def _run_recover(args: argparse.Namespace) -> int:
    profile, reviews = _context(args)
    batch = _load_batch(args.export / "batch.json")
    tables = _load_tables(args.export, batch)
    previous_profile = (
        check_profile(load_file(args.previous_profile)) if args.previous_profile else None
    )
    if args.state is None:
        report = dry_run(
            batch,
            tables,
            profile,
            reviews,
            args.as_of,
            previous_profile=previous_profile,
            include_plan=args.plan,
        )
    else:
        state = PrivateState(args.state)
        with state.lock():
            report = dry_run(
                batch,
                tables,
                profile,
                reviews,
                args.as_of,
                state.reports(),
                previous_profile=previous_profile,
                include_plan=args.plan,
            )
            state.save(report)
    output = receipt(report)
    if args.coverage:
        output["coverage"] = coverage(report)
    if args.plan:
        output["sync_plan"] = {key: report["sync_plan"][key] for key in ("status", "counts")}
    emit(output)  # only the part that names no record reaches the terminal
    return _EXIT[report["status"]]


def _configure_register(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("batches", type=Path, nargs="+", help="batch.json of each export found")
    _shared(parser)


def _run_register(args: argparse.Namespace) -> int:
    profile, reviews = _context(args)
    paths = args.batches
    batches = [_load_batch(path) for path in paths]
    faults: list[tuple[RecoveryReason, ...]] = [()] * len(batches)
    if profile is not None and is_confirmed(profile, reviews, args.as_of):
        for i, (path, batch) in enumerate(zip(paths, batches, strict=True)):
            if not identity_faults(profile, batch, args.as_of):
                faults[i] = verify_sheets(batch, _load_tables(path.parent, batch), profile)
    result = discover(profile, batches, reviews, args.as_of, sheet_faults=faults)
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
