"""`oc consensus ...`"""

from __future__ import annotations

import argparse
from pathlib import Path

from oc.consensus.analyze import analyze
from oc.consensus.membership import explain_change
from oc.consensus.profiles import PROFILES, protocol_index
from oc.consensus.recordings import ADAPTERS, read
from oc.consensus.trace import Trace
from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.contracts import SourceRef
from oc.core.extensions import Command
from oc.core.paths import read_below
from oc.systems.catalog import catalog


def _analyze(args: argparse.Namespace) -> int:
    result = analyze(Trace.from_dict(load_file(args.file)), catalog())
    emit(result)
    return NO_DECISION if result["safety"]["state"] == "UNRESOLVED" else OK


def _convert(args: argparse.Namespace) -> int:
    source = SourceRef.from_dict(load_file(args.source))
    data = read_below(args.checkout, source.path)
    trace = read(args.adapter, data, source, args.case)
    Trace.from_dict(trace)
    emit(trace)
    return OK


def _profiles(_: argparse.Namespace) -> int:
    emit(
        {
            "protocols": protocol_index(catalog()),
            "profiles": [
                {
                    "profile_id": item.profile_id,
                    "family": item.family,
                    "card_id": item.card_id,
                    "epoch_name": item.epoch_name,
                    "membership_takes_effect": item.takes_effect,
                    "implementation": item.implementation,
                }
                for item in PROFILES.values()
            ],
        }
    )
    return OK


def _change(args: argparse.Namespace) -> int:
    emit(explain_change(args.old.split(","), args.new.split(",")))
    return OK


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    sub = actions.add_parser("analyze", help="annotate a trace")
    sub.add_argument("file", type=Path)
    sub.set_defaults(_consensus=_analyze)
    sub = actions.add_parser("convert", help="turn a recorded result into a trace")
    sub.add_argument("adapter", choices=sorted(ADAPTERS))
    sub.add_argument("checkout", type=Path, help="local checkout that holds the recording")
    sub.add_argument("--source", type=Path, required=True, help="SourceRef of the recording")
    sub.add_argument("--case", required=True)
    sub.set_defaults(_consensus=_convert)
    sub = actions.add_parser("profiles", help="list protocols and readable traces")
    sub.set_defaults(_consensus=_profiles)
    sub = actions.add_parser("change", help="compare the majorities of two member sets")
    sub.add_argument("old", help="comma-separated members")
    sub.add_argument("new", help="comma-separated members")
    sub.set_defaults(_consensus=_change)


def run(args: argparse.Namespace) -> int:
    code: int = args._consensus(args)
    return code


COMMANDS = (Command("consensus", "explain consensus traces", configure, run),)
