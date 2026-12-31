"""`oc operations`: summarize a local event log."""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.extensions import Command
from oc.operations.control import Store, check_limits
from oc.operations.health import health
from oc.operations.metrics import summarize_log
from oc.operations.render import markdown
from oc.operations.telemetry import EventLog


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("events", type=Path, help="event log, one JSON event per line")
    parser.add_argument("--limits", type=Path, required=True)
    parser.add_argument("--markdown", type=Path, help="also write a readable summary to this file")


def _run(args: argparse.Namespace) -> int:
    args.events.stat()  # a missing log is an error, not an empty one
    summary = summarize_log(EventLog(args.events), load_file(args.limits))
    if args.markdown:
        args.markdown.write_text(markdown(summary), encoding="utf-8")
    emit(summary)
    latency = summary.get("latency_check")
    ready = summary["complete"] and (latency is None or latency["status"] == "WITHIN_LIMIT")
    return OK if ready else NO_DECISION


def _configure_health(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "state", type=Path, help="directory with the control and restrictions files"
    )
    parser.add_argument("--limits", type=Path, required=True)
    parser.add_argument("--policy-revision", required=True)
    parser.add_argument("--index-revision", help="expected active index revision")
    parser.add_argument("--model-revision", help="expected active model revision")
    parser.add_argument("--events", type=Path, help="optionally compare with this local event log")


def _run_health(args: argparse.Namespace) -> int:
    report = health(
        Store(args.state),
        load_file(args.limits),
        args.policy_revision,
        index_revision=args.index_revision,
        model_revision=args.model_revision,
        events=EventLog(args.events) if args.events else None,
    )
    emit(report)
    return OK if report["status"] == "READY" else NO_DECISION


def _configure_maintenance(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("events", type=Path, help="existing local event log")
    parser.add_argument("--apply", action="store_true", help="apply the atomic compaction")
    parser.add_argument("--as-of", help="explicit cutoff for a torn tail or retention")
    parser.add_argument("--expire-with", type=Path, help="limits document for authorized expiry")


def _run_maintenance(args: argparse.Namespace) -> int:
    args.events.stat()
    days = check_limits(load_file(args.expire_with))["retention_days"] if args.expire_with else None
    report = EventLog(args.events).maintain(apply=args.apply, days=days, as_of=args.as_of)
    emit(report)
    return NO_DECISION if report["loss_markers"] else OK


COMMANDS = (
    Command(
        "operations-maintain",
        "plan or apply local log compaction",
        _configure_maintenance,
        _run_maintenance,
    ),  # fmt: skip
    Command("operations", "summarize a local event log", _configure, _run),
    Command(
        "operations-health", "inspect a local control snapshot", _configure_health, _run_health
    ),
)
