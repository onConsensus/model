"""`oc route`."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import NO_DECISION, OK, emit
from oc.core.contracts import Task
from oc.core.extensions import Command, known_tools
from oc.core.interfaces import HumanDecision
from oc.core.offline import SnapshotPolicy
from oc.router.registry import Registry
from oc.router.routing import route


class NoReviews:
    """Used until the review area (#6) provides a registry. Nothing is qualified."""

    def decisions(self, subject_digest: str, as_of: str) -> Sequence[HumanDecision]:
        return ()


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "bundle",
        type=Path,
        help="directory with task, policy, request, environment and registry .json files",
    )


def _run(args: argparse.Namespace) -> int:
    bundle: Path = args.bundle
    tools = known_tools()
    document = route(
        Task.from_dict(load_file(bundle / "task.json"), known_tools=tools),
        load_file(bundle / "request.json"),
        load_file(bundle / "environment.json"),
        Registry(load_file(bundle / "registry.json")),
        rights=SnapshotPolicy.load(bundle / "policy.json"),
        reviews=NoReviews(),
        tools=tools,
    )
    emit(document)
    return NO_DECISION if document["kind"] == "ABSTAIN" else OK


COMMANDS = (Command("route", "choose an exact tool, a model or abstention", _configure, _run),)
