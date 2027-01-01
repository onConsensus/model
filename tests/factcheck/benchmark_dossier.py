"""Measure repeatability and elapsed time on authored public development cases."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from statistics import median
from time import perf_counter_ns

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from factcheck.dossier_cases import ARTICLE, files
from factcheck.study import AS_OF
from oc.core.canonical import digest_object, pretty
from oc.core.contracts import SourceRef
from oc.core.offline import SnapshotPolicy
from oc.factcheck.dossier import dossier
from oc.factcheck.facts import Evidence

_REPETITIONS = 50
_CASES = (
    ("clean", ARTICLE, {}, None),
    ("abstract_value", ARTICLE.replace(b"41.25 ms", b"52.25 ms", 1), {},
     "FACTCHECK_VALUE_DIFFERS"),
    ("figure_reference", ARTICLE.replace(b"Figure #latency", b"Figure #lost"), {},
     "FACTCHECK_VISUAL_REFERENCE_UNRESOLVED"),
    ("methods", ARTICLE.replace(b"## Methods", b"## Overview"), {},
     "FACTCHECK_SECTION_METHODS_MISSING"),
    ("citation", ARTICLE.replace(b"[^result]", b"[^absent]", 1), {},
     "FACTCHECK_CITATION_TARGET_MISSING"),
    ("truncated_bars", ARTICLE, {"ticks": ["35", "45", "55", "65"]},
     "FACTCHECK_CHART_BAR_BASELINE_REVIEW"),
    ("denominator", ARTICLE, {"measure": "rate"}, "FACTCHECK_CHART_DENOMINATOR_UNSTATED"),
    ("denominator_display", ARTICLE, {"measure": "rate", "denominators": [40, 50]},
     "FACTCHECK_CHART_TABLE_DENOMINATOR_UNSTATED"),
)  # fmt: skip


class Fixture:
    def __init__(self, bundle: dict[str, bytes]) -> None:
        self.files = bundle

    def read(self, source: SourceRef) -> bytes:
        return self.files[source.path]


def main() -> int:
    elapsed = []
    results = []
    for case, article, changes, expected in _CASES:
        bundle = files(article, **changes)
        request = json.loads(bundle["request.json"])
        rights = SnapshotPolicy(json.loads(bundle["policy.json"]))
        output = None
        for _ in range(_REPETITIONS):
            reader = Evidence(Fixture(bundle), rights, rights.revision, AS_OF)
            started = perf_counter_ns()
            report = dossier(article, request, reader)
            elapsed.append(perf_counter_ns() - started)
            if output is not None and report != output:
                raise ValueError("the dossier changed during replay")
            output = report
        assert output is not None  # noqa: S101 - _REPETITIONS is positive
        codes = sorted({f["code"] for f in output["findings"]})
        matches = expected in codes if expected else not codes
        results.append({"case": case, "expected": expected, "found": codes, "matched": matches,
                        "digest": digest_object("factcheck.benchmark.report", output)})  # fmt: skip
    matched = sum(result["matched"] for result in results)
    print(pretty({"basis": "synthetic", "cases": results, "matched": matched,
                  "denominator": len(results), "repetitions": _REPETITIONS,
                  "median_ns": int(median(elapsed))}), end="")  # fmt: skip
    return 0 if matched == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
