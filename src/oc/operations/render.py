"""A summary as Markdown for people. It adds no number that the JSON lacks."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

RATE_NAMES = {
    "verified": "Tasks verified by a person",
    "unsupported_assertion": "Unsupported assertions",
    "incorrect_citation": "Incorrect citations",
    "false_assurance": "Attempts with false assurance",
    "reproduction_matched": "Authorized reproductions that matched",
    "reviewer_correction": "Reviews that corrected the result",
    "change_accepted": "Changes accepted",
    "build_passed": "Builds passed",
    "regression_found": "Changes with a regression",
    "critical_defect_escaped": "Accepted changes with a critical defect",
}


def _percent(ppm: int | None) -> str:
    return "not measured" if ppm is None else f"{ppm / 10_000:.1f}%"


def _rate(item: Mapping[str, Any]) -> str:
    if item["denominator"] == 0:
        return "| 0 of 0 | not measured | |"
    interval = f"{_percent(item['low_ppm'])} to {_percent(item['high_ppm'])}"
    count = f"{item['numerator']} of {item['denominator']}"
    return f"| {count} | {_percent(item['rate_ppm'])} | {interval} |"


def _money(value: int | None) -> str:
    if value is None:
        return "unknown"
    dollars, microusd = divmod(value, 1_000_000)
    return f"{dollars}.{microusd:06d} USD"


def _cost(item: Mapping[str, Any]) -> str:
    if item["per_unit_microusd"] is None:
        return f"not available ({item['reason_code']}); total {_money(item['total_microusd'])}"
    total = f"{_money(item['total_microusd'])} for {item['units']}"
    return f"{_money(item['per_unit_microusd'])} ({total})"


def markdown(summary: Mapping[str, Any]) -> str:
    overall, retention = summary["overall"], summary["retention"]
    span = "no events"
    if summary["first_day"]:
        span = f"{summary['first_day'][:10]} to {summary['last_day'][:10]}"
    review = (
        "review receipt referenced"
        if retention["review_digest"]
        else "**independent review pending**"
    )
    lines = [
        "# Operations summary",
        "",
        f"Days: {span}. Attempts: {overall['attempts']} for {overall['tasks']} tasks, "
        f"{overall['failed_attempts']} failed.",
        "",
    ]
    if not summary["complete"]:
        lines += [
            f"**The log is incomplete** ({summary['missing_attempts']} attempts missing). "
            "Costs are therefore unknown.",
            "",
        ]
    if latency := summary.get("latency_check"):
        lines += [
            f"- Latency: {latency['status'].lower().replace('_', ' ')}, "
            f"{latency['measured_attempts']} of {latency['attempts']} attempts measured, "
            f"p95 limit {latency['limit_ms']} ms.",
            "",
        ]
    lines += [
        f"- Cost per verified task: {_cost(overall['cost_per_verified_task'])}",
        f"- Cost per accepted change: {_cost(overall['cost_per_accepted_change'])}",
        f"- Retention: {retention['days']} days, {review}",
        "",
        "| Measure | Count | Rate | 95% interval |",
        "|---|---|---|---|",
    ]
    lines += [f"| {label} {_rate(overall['rates'][name])}" for name, label in RATE_NAMES.items()]
    lines += [
        "",
        "| Family | Tasks | Attempts | Verified | Cost per verified task |",
        "|---|---|---|---|---|",
    ]
    for name, block in summary["families"].items():
        verified = block["rates"]["verified"]
        lines.append(
            f"| {name.replace('_', ' ')} | {block['tasks']} | {block['attempts']} "
            f"| {verified['numerator']} of {verified['denominator']} "
            f"| {_cost(block['cost_per_verified_task'])} |"
        )
    lines += ["", "| Incident | Attempts |", "|---|---|"]
    lines += [f"| {name} | {count} |" for name, count in sorted(overall["incidents"].items())]
    if not overall["incidents"]:
        lines.append("| none recorded | 0 |")
    return "\n".join([*lines, "", f"Summary digest: `{summary['summary_digest']}`", ""])
