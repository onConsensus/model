"""`oc operations`: summarize a local event log."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.extensions import Command
from oc.operations.control import Store
from oc.operations.health import health
from oc.operations.metrics import summarize
from oc.operations.render import markdown
from oc.operations.telemetry import EventLog


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("events", type=Path, help="event log, one JSON event per line")
    parser.add_argument("--limits", type=Path, required=True)
    parser.add_argument("--markdown", type=Path, help="also write a readable summary to this file")


def _run(args: argparse.Namespace) -> int:
    args.events.stat()  # a missing log is an error, not an empty one
    events, complete = EventLog(args.events).read()
    summary = summarize(events, load_file(args.limits), log_complete=complete)
    if args.markdown:
        args.markdown.write_text(markdown(summary), encoding="utf-8")
    emit(summary)
    return OK if summary["complete"] else NO_DECISION


def _configure_health(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "state", type=Path, help="directory with the control and restrictions files"
    )
    parser.add_argument("--limits", type=Path, required=True)
    parser.add_argument("--policy-revision", required=True)
    parser.add_argument("--index-revision", help="expected active index revision")


def _run_health(args: argparse.Namespace) -> int:
    report = health(
        Store(args.state),
        load_file(args.limits),
        args.policy_revision,
        index_revision=args.index_revision,
    )
    emit(report)
    return OK if report["status"] == "READY" else NO_DECISION


COMMANDS = (
    Command("operations", "summarize a local event log", _configure, _run),
    Command(
        "operations-health", "inspect a local control snapshot", _configure_health, _run_health
    ),
)
