"""Reproducible benchmark over invented recovery export rows."""

from __future__ import annotations

import argparse
from time import perf_counter_ns

from oc.core.canonical import pretty
from oc.recovery.assessment import coverage
from oc.recovery.reconcile import dry_run, report_digest
from oc.review.ledger import ReviewLedger
from recovery.exports import AS_OF, confirmation, evidence, export, newer, profile, resource


def measure(*, timing: bool = False):
    described = profile()
    ledger = ReviewLedger(confirmation(described).document)

    def reports(start: int):
        resources = [
            resource(
                f"FIX-R-{number}",
                Result=f"Invented outcome FIX-EV-{number}.",
                Topic="distributed systems" if number % 2 else "AI",
            )
            for number in range(start, start + 1000)
        ]
        evidence_rows = [
            evidence(f"FIX-EV-{number}", f"FIX-R-{number}") for number in range(start, start + 1000)
        ]
        return resources, evidence_rows

    old, old_tables = export(*reports(0))
    before = dry_run(old, old_tables, described, ledger, AS_OF)
    current, tables = export(*reports(10), **newer())
    samples = []
    digest = None
    for _ in range(5 if timing else 1):
        start = perf_counter_ns()
        report = dry_run(current, tables, described, ledger, AS_OF, [before], include_plan=True)
        aggregate = coverage(report)
        samples.append(perf_counter_ns() - start)
        found = report_digest(report)
        if digest is not None and digest != found:
            raise AssertionError("recovery report did not replay")
        digest = found
        if report["sync_plan"]["counts"] != {
            "NEW_CANDIDATE": 20,
            "UNCHANGED": 1980,
            "UNOBSERVED": 20,
        }:
            raise AssertionError("incremental plan differs from the fixture's known identities")
    result = {
        "resource_rows": 1000,
        "evidence_rows": 1000,
        "actions": report["sync_plan"]["counts"],
        "declared_sources": aggregate["declared_sources"],
        "verified_sources": aggregate["verified_sources"],
        "report_digest": digest,
    }
    if timing:
        result["median_us"] = sorted(samples)[2] // 1000
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timing", action="store_true")
    print(pretty(measure(timing=parser.parse_args().timing)))
