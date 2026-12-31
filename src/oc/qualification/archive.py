"""Preserve non-passing scored rows on a custodian's machine."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Any

from oc.core.canonical import canonical_bytes, digest_bytes, digest_object
from oc.core.contracts import SCHEMA_VERSION
from oc.core.errors import OcError
from oc.evaluation.report import aggregate
from oc.evaluation.suite import check_sealed
from oc.qualification.reasons import QualificationReason as R


def archive_failures(directory: Path, candidate: Any, baseline: Any) -> str:
    """Save failed scored rows from two already available reports. Return only the file digest.

    The caller is the independent evaluator. This function never opens a suite,
    an answer key, or a result from another machine.
    """
    lookup = ("suite_digest", "scorer", "split")
    for report in (candidate, baseline):
        check_sealed("report", report)
        if (
            report["split"] != "qualification"
            or report["results"] is None
            or report["results_digest"] != digest_object("evaluation_results", report["results"])
        ):
            raise OcError(
                R.QUALIFICATION_PRIVATE_INPUT, "a complete scored private report is needed"
            )
    if any(candidate[key] != baseline[key] for key in lookup):
        raise OcError(R.QUALIFICATION_RUN_MISMATCH, "the scored reports are from different suites")
    paired = []
    for report in (candidate, baseline):
        rows = {item["case_id"]: item["family"] for item in report["results"]}
        if len(rows) != len(report["results"]) or len(rows) != report["overall"]["cases"]:
            raise OcError(R.QUALIFICATION_REPORT_INCONSISTENT, "incomplete case coverage")
        paired.append(rows)
    if paired[0] != paired[1]:
        raise OcError(R.QUALIFICATION_RUN_MISMATCH, "the scored reports cover different cases")

    archives = {
        label: {
            "report_digest": aggregate(report)["report_digest"],
            "failed_cases": [row for row in report["results"] if not row["correct"]],
        }
        for label, report in (("candidate", candidate), ("baseline", baseline))
    }
    payload = canonical_bytes({"schema_version": SCHEMA_VERSION, "reports": archives})
    digest = digest_bytes(payload)
    root = directory.resolve()
    name = digest.removeprefix("sha256:") + ".json"
    try:
        if directory.is_symlink() or any(
            (parent / ".git").exists() or (parent / ".git").is_symlink()
            for parent in (root, *root.parents)
        ):
            raise OcError(R.QUALIFICATION_PRIVATE_INPUT, "archive directory must be outside Git")
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            status = os.fstat(fd)
            if status.st_uid != os.geteuid() or stat.S_IMODE(status.st_mode) != 0o700:
                raise OcError(R.QUALIFICATION_PRIVATE_INPUT, "archive directory must be private")
            handle, temporary = tempfile.mkstemp(prefix=".qualification-", dir=root)
            fresh = Path(temporary)
            try:
                with os.fdopen(handle, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(fresh.name, name, src_dir_fd=fd, dst_dir_fd=fd)
                os.fsync(fd)
            finally:
                fresh.unlink(missing_ok=True)
        finally:
            os.close(fd)
    except OSError:
        raise OcError(R.QUALIFICATION_PRIVATE_INPUT, "archive cannot be written safely") from None
    return digest
