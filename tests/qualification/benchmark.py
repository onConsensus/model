"""Measure public handoff and synthetic metadata profiling. No case scoring."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from time import perf_counter_ns
from typing import Any

from oc.core.canonical import digest_object, load_file, pretty
from oc.evaluation.criteria import load_criteria
from oc.qualification.profile import build_profile
from oc.qualification.release import handoff_manifest, readiness
from oc_testing import FIXTURES
from qualification.bundles import release
from qualification.test_assurance import protocol
from qualification.test_profile import invented


def measure(action: Callable[[], Any], repetitions: int) -> dict[str, Any]:
    expected = action()
    samples = []
    for _ in range(repetitions):
        start = perf_counter_ns()
        value = action()
        samples.append(perf_counter_ns() - start)
        if value != expected:
            raise RuntimeError("qualification metadata replay changed")
    samples.sort()
    median_ns = (samples[len(samples) // 2] + samples[~(len(samples) // 2)]) // 2
    return {
        "median_us": median_ns // 1000,
        "digest": digest_object("qualification_benchmark", expected),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=25)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 200:
        parser.error("--repeats must be between 1 and 200")
    ready = readiness(release())
    manifest = load_file(FIXTURES / "evaluation/development/suite.json")
    criteria = load_criteria("qualification")
    manifests, labels = invented()
    design = protocol(manifests)
    print(pretty({
        "basis": "synthetic_metadata", "repetitions": args.repeats,
        "public_handoff": measure(lambda: handoff_manifest(ready, None, manifest, criteria),
                                  args.repeats),
        "classified_cases": sum(len(labels[split]) for split in ("qualification", "reserve")),
        "custodian_profile": measure(lambda: list(build_profile(design, manifests, labels)),
                                     args.repeats),
    }), end="")  # fmt: skip


if __name__ == "__main__":
    main()
