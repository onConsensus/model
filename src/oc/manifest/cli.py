"""`oc evidence` and `oc replay-plan`. Both only read."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from oc.core.canonical import load_file
from oc.core.cli import DENIED, NO_DECISION, OK, REFUSED, USAGE, emit
from oc.core.contracts import Outcome, parse_time
from oc.core.extensions import Command
from oc.core.interfaces import RightsEvaluator
from oc.core.offline import SnapshotPolicy
from oc.core.paths import read_below
from oc.core.schema import validate
from oc.manifest.catalog import build_catalog, latest_package
from oc.manifest.dossier import compare_artifacts, dossier
from oc.manifest.manifest import RightsContext, build_manifest
from oc.manifest.package import read_package
from oc.manifest.reasons import ManifestReason
from oc.manifest.records import DirectoryFiles, EvidenceFiles, GitFiles
from oc.manifest.replay import replay_plan
from oc.manifest.runs import read_ledger, read_run
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy

EXIT = {Outcome.PASS: OK, Outcome.UNKNOWN: NO_DECISION, Outcome.FAIL: REFUSED}


def _configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    catalog = actions.add_parser("catalog", help="index protocols, packages and editions")
    catalog.add_argument("root", type=Path)
    verify = actions.add_parser("verify", help="check one package against its inventory")
    verify.add_argument("root", type=Path)
    verify.add_argument("package", help="path below the root, methodology/evidence/<commit>")
    manifest = actions.add_parser("manifest", help="write the reproducibility manifest")
    manifest.add_argument("root", type=Path)
    manifest.add_argument("package")
    manifest.add_argument("--study", required=True)
    manifest.add_argument("--run-record", help="Actions record of the run, below the root")
    manifest.add_argument("--ledger", help="case ledger, below the root")
    manifest.add_argument("--policy", type=Path, help="policy snapshot that settles rights")
    manifest.add_argument("--dossier", action="store_true", help="audit registered replay controls")
    manifest.add_argument("--environment", type=Path, help="staged environment for the dossier")
    manifest.add_argument("--as-of", help="UTC time at which rights are evaluated")
    manifest.add_argument("--reviews", type=Path, help="review ledger for a source-rights policy")
    latest = actions.add_parser("latest", help="show the package the archive calls newest")
    latest.add_argument("root", type=Path)
    latest.add_argument("--study", required=True)
    for command in (catalog, verify, manifest, latest):
        command.add_argument("--revision", help="exact commit from a local Git repository")


def _run(args: argparse.Namespace) -> int:
    files: EvidenceFiles = (
        GitFiles(args.root, args.revision) if args.revision else DirectoryFiles(args.root)
    )
    if args.action == "catalog":
        catalog = build_catalog(files)
        validate(catalog, "v1/manifest/catalog.schema.json")
        emit(catalog)
        return OK
    if args.action == "latest":
        found = latest_package(files, args.study)
        emit({"study": args.study, "latest": found})
        return OK if found else NO_DECISION
    package = read_package(files, args.package)
    if args.action == "verify":
        emit(
            {
                "package": package.path,
                "source_commit": package.source_commit,
                "manifest_digest": package.manifest_digest,
                "receipt_digest": package.receipt_digest,
                "files": len(package.files),
                "studies": list(package.studies),
                "findings": package.findings.to_list(),
                "verdict": package.findings.verdict.value,
            }
        )
        return EXIT[package.findings.verdict]
    if (args.policy is None) != (args.as_of is None) or (args.reviews and not args.policy):
        print("oc evidence manifest: --policy and --as-of go together", file=sys.stderr)
        return USAGE
    rights = None
    if args.policy is not None:
        parse_time(args.as_of, "as_of")
        document = load_file(args.policy)
        evaluator: RightsEvaluator
        if isinstance(document, dict) and ("scopes" in document or args.reviews):
            policy = RightsPolicy(
                document, ReviewLedger(load_file(args.reviews)) if args.reviews else None
            )
            evaluator, revision = policy, policy.revision
        else:
            snapshot = SnapshotPolicy(document)
            evaluator, revision = snapshot, snapshot.revision
        rights = RightsContext(evaluator, revision, args.as_of)
    if args.environment and not args.dossier:
        print("oc evidence manifest: --environment requires --dossier", file=sys.stderr)
        return USAGE
    manifest = build_manifest(
        files,
        package,
        args.study,
        run=read_run(files.read(args.run_record), args.run_record) if args.run_record else None,
        ledger=read_ledger(files.read(args.ledger), args.ledger) if args.ledger else None,
        rights=rights,
        include_record_digests=True,
        include_provenance=args.dossier,
    )
    if args.dossier:
        report = dossier(manifest, load_file(args.environment) if args.environment else None)
        emit(report)
    else:
        emit(manifest)
    if any(item["code"] == ManifestReason.MANIFEST_RIGHTS_DENIED for item in manifest["findings"]):
        return DENIED
    if args.dossier and report["replay"]["status"] != "READY" and manifest["verdict"] == "PASS":
        return NO_DECISION
    return EXIT[Outcome(manifest["verdict"])]


def _configure_plan(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--environment", type=Path, help="what is known of the machine")


def _run_plan(args: argparse.Namespace) -> int:
    environment = load_file(args.environment) if args.environment else None
    plan = replay_plan(load_file(args.manifest), environment)
    emit(plan)
    return OK if plan["status"] == "READY" else NO_DECISION


def _configure_compare(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("manifest", type=Path)
    parser.add_argument("archived", type=Path)
    parser.add_argument("candidate", type=Path)


def _run_compare(args: argparse.Namespace) -> int:
    left, right = args.archived, args.candidate
    report = compare_artifacts(
        load_file(args.manifest),
        read_below(left.parent, left.name),
        read_below(right.parent, right.name),
    )
    emit(report)
    return (
        EXIT[Outcome(report["exact_bytes"])]
        if report["archive_binding"] == "PASS"
        else (EXIT[Outcome(report["archive_binding"])])
    )


COMMANDS = (
    Command(
        "evidence-compare",
        "compare exact bytes and registered semantic checks",
        _configure_compare,
        _run_compare,
    ),
    Command("evidence", "index, verify and describe evidence packages", _configure, _run),
    Command("replay-plan", "list what a replay needs; starts nothing", _configure_plan, _run_plan),
)
