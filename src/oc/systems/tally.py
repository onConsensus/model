"""Counts small invented votes and shows what the written rule leaves open.

A tie is settled only by a tie rule that the case states. Without one, every
way of breaking it is tried: the result is determined if they all agree and
undetermined otherwise.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from fractions import Fraction
from itertools import combinations
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.schema import validate
from oc.systems.apportionment import quota_parts
from oc.systems.reasons import SystemsReason

R = SystemsReason

CASE = "v1/systems/decision_case.schema.json"
NO_CHANGE = "no-change"

type Result = tuple[str, ...]


def percent(part: int, whole: int) -> str:
    """Two decimal places, rounding half to even, without floats."""
    hundredths = round(Fraction(part * 10_000, whole))
    return f"{hundredths // 100}.{hundredths % 100:02d}"


def _invalid(detail: str) -> OcError:
    return OcError(SystemsReason.SYSTEMS_CASE_INVALID, detail)


class _Count:
    """One case. `ties` and `rounds` describe the path that the result follows."""

    def __init__(self, case: Mapping[str, Any]) -> None:
        self.case = case
        self.rule = case["rule"]
        self.options: list[str] = case["options"]
        self.order: list[str] | None = (
            self.rule["tie_order"] if self.rule["tie_rule"] == "DECLARED_ORDER" else None
        )
        self.rounds: list[dict[str, int]] = []
        self.ties: list[dict[str, Any]] = []
        self._runoff_results: dict[tuple[str, ...], tuple[str, ...]] = {}

    def choices(self, tied: Sequence[str], pick: int) -> Iterator[tuple[str, ...]]:
        """Every way to pick `pick` of the tied options, the declared one first."""
        tied = sorted(tied)
        first: tuple[str, ...] | None = None
        if self.order is not None:
            first = tuple(sorted(sorted(tied, key=self.order.index)[:pick]))
            yield first
        for option in combinations(tied, pick):
            if option != first:
                yield option

    def first_choices(self, remaining: Sequence[str]) -> dict[str, int]:
        counts = dict.fromkeys(remaining, 0)
        for ballot in self.case["ballots"]:
            top = next((name for name in ballot["ranking"] if name in counts), None)
            if top is not None:
                counts[top] += ballot["count"]
        return counts

    def note(self, record: bool, counts: dict[str, int], tied: Sequence[str]) -> None:
        if record:
            if len(tied) > 1:
                self.ties.append({"round": len(self.rounds) + 1, "tied": sorted(tied)})
            self.rounds.append(counts)

    def plurality(self, *, approval: bool = False) -> Iterator[Result]:
        if approval:
            counts = dict.fromkeys(self.options, 0)
            for ballot in self.case["ballots"]:
                for option in ballot["approvals"]:
                    counts[option] += ballot["count"]
        else:
            counts = self.first_choices(self.options)
        best = max(counts.values())
        tied = [name for name, count in counts.items() if count == best]
        self.note(True, counts, tied)
        if len(tied) > 1 and self.rule["tie_rule"] == "STATUS_QUO":
            yield (NO_CHANGE,)
        yield from self.choices(tied, 1)

    def runoff(self, remaining: tuple[str, ...], record: bool) -> tuple[str, ...]:
        """Memoize possible winners by the surviving set, retaining one observed path."""
        if not record and remaining in self._runoff_results:
            return self._runoff_results[remaining]
        counts = self.first_choices(remaining)
        total, best = sum(counts.values()), max(counts.values())
        if 2 * best > total or len(remaining) == 1:
            self.note(record, counts, ())
            winners: tuple[str, ...] = (max(counts, key=lambda name: counts[name]),)
        else:
            low = min(counts.values())
            tied = [name for name in remaining if counts[name] == low]
            self.note(record, counts, tied)
            # Retain the declared tie order, or one diagnostic path if none is given.
            possible: list[str] = []
            for index, kept in enumerate(self.choices(tied, len(tied) - 1)):
                gone = next(name for name in tied if name not in kept)
                following = tuple(name for name in remaining if name != gone)
                possible.extend(self.runoff(following, record=record and index == 0))
            winners = tuple(dict.fromkeys(possible))
        self._runoff_results[remaining] = winners
        return winners

    def remainder(self) -> Iterator[Result]:
        """Largest remainder: whole quotas first, then the largest fractions."""
        seats = self.rule["seats"]
        counts = self.first_choices(self.options)
        parts = quota_parts(counts, seats)
        whole = {name: part[0] for name, part in parts.items()}
        rest = {name: part[1] for name, part in parts.items()}
        left = seats - sum(whole.values())
        ranked = sorted(rest, key=lambda name: -rest[name])
        edge = rest[ranked[left - 1]] if left else None
        safe = [name for name in ranked if edge is not None and rest[name] > edge]
        tied = [name for name in ranked if rest[name] == edge]
        contested = tied if len(safe) + len(tied) > left else []
        self.note(True, counts, contested)
        for extra in self.choices(tied, left - len(safe)) if left else [()]:
            won = {*safe, *extra}
            yield tuple(f"{name}:{whole[name] + (name in won)}" for name in sorted(counts))


def _check(case: Mapping[str, Any]) -> None:
    rule, options = case["rule"], case["options"]
    weighted = rule["method"] == "WEIGHTED_THRESHOLD"
    if weighted != bool(case["members"]) or weighted == bool(case["ballots"]):
        raise _invalid("a weighted threshold needs members, every other method needs ballots")
    if weighted != (rule["quota"] is not None):
        raise _invalid("a quota belongs to a weighted threshold")
    if rule["minimum_affirmative"] is not None and not weighted:
        raise _invalid("a minimum number of members belongs to a weighted threshold")
    if (rule["method"] == "LARGEST_REMAINDER") != (rule["seats"] is not None):
        raise _invalid("seats belong to an allocation")
    ordered = rule["tie_rule"] == "DECLARED_ORDER"
    if ordered != bool(rule["tie_order"]) or (ordered and set(rule["tie_order"]) != set(options)):
        raise _invalid("a declared tie order must list every option, and only then")
    if rule["tie_rule"] == "STATUS_QUO" and rule["method"] != "PLURALITY":
        raise _invalid("a status quo tie rule applies only to a tie for first place")
    approval = rule["method"] == "APPROVAL"
    field = "approvals" if approval else "ranking"
    for ballot in case["ballots"]:
        if set(ballot) != {"count", field} or not set(ballot[field]) <= set(options):
            raise _invalid("ballot type or option does not match the rule")
        if rule["method"] == "BALLOT_THRESHOLD" and len(ballot[field]) > 1:
            raise _invalid("a threshold ballot names at most one position")
    threshold = rule.get("threshold")
    if (threshold is not None) != (rule["method"] == "BALLOT_THRESHOLD"):
        raise _invalid("only a ballot threshold uses a fractional threshold")
    if threshold is not None and (
        len(options) != 2
        or threshold["affirmative"] not in options
        or threshold["numerator"] > threshold["denominator"]
        or rule["tie_rule"] is not None
    ):
        raise _invalid("a ballot threshold needs two options, a valid share and no tie override")
    names = [member["member_id"] for member in case["members"]]
    if len(set(names)) != len(names):
        raise _invalid("a member appears twice")
    participated = _participated(case)
    if case["eligible"] is not None and case["eligible"] < participated:
        raise _invalid("more participants than eligible voters")


def _participated(case: Mapping[str, Any]) -> int:
    present: int = sum(member["position"] != "ABSENT" for member in case["members"])
    ballots: int = sum(ballot["count"] for ballot in case["ballots"])
    return present + ballots


def _weighted(case: Mapping[str, Any]) -> Result:
    yes = [member for member in case["members"] if member["position"] == "AFFIRMATIVE"]
    minimum = case["rule"]["minimum_affirmative"] or 0
    passed = sum(m["weight"] for m in yes) >= case["rule"]["quota"] and len(yes) >= minimum
    return ("adopted",) if passed else ("not-adopted",)


def _ballot_threshold(
    counted: _Count,
    valid: int,
    participated: int,
) -> tuple[list[Result], str | None, dict[str, Any]]:
    rule = counted.rule["threshold"]
    base = {
        "VALID_BALLOTS": valid,
        "PARTICIPANTS": participated,
        "ELIGIBLE": counted.case["eligible"],
    }[rule["base"]]
    counts = counted.first_choices(counted.options)
    counted.note(True, counts, ())
    yes = counts[rule["affirmative"]]
    detail = {
        "affirmative": yes,
        "denominator": base,
        "base": rule["base"],
        "threshold": str(Fraction(rule["numerator"], rule["denominator"])),
        "operator": rule["operator"],
    }
    if base is None:
        return [], R.SYSTEMS_ELECTORATE_UNKNOWN.value, detail
    if not valid or not base:
        return [], R.SYSTEMS_NO_VALID_BALLOT.value, detail
    left, right = yes * rule["denominator"], base * rule["numerator"]
    met = left >= right if rule["operator"] == "AT_LEAST" else left > right
    return [("adopted" if met else "not-adopted",)], None, detail


def count(case: Any) -> dict[str, Any]:
    """Apply the rule exactly as the case states it."""
    check_version(case)
    validate(case, CASE)
    _check(case)
    rule = case["rule"]
    counted = _Count(case)
    codes: set[str] = set()
    participated = _participated(case)
    field = "approvals" if rule["method"] == "APPROVAL" else "ranking"
    valid = sum(b["count"] for b in case["ballots"] if b[field])
    results: list[Result] = []
    trace: dict[str, Any] = {}
    if rule["participation_quorum"] is not None and participated < rule["participation_quorum"]:
        codes.add(SystemsReason.SYSTEMS_QUORUM_NOT_MET.value)
        results = [("no-decision",)]
    elif rule["method"] == "WEIGHTED_THRESHOLD":
        results = [_weighted(case)]
    elif rule["method"] == "BALLOT_THRESHOLD":
        results, reason, detail = _ballot_threshold(counted, valid, participated)
        trace["threshold_check"] = detail
        if reason is not None:
            codes.add(reason)
    elif not valid:
        codes.add(SystemsReason.SYSTEMS_NO_VALID_BALLOT.value)
    elif rule["method"] in ("PLURALITY", "APPROVAL"):
        results = list(counted.plurality(approval=rule["method"] == "APPROVAL"))
    elif rule["method"] == "INSTANT_RUNOFF":
        results = [(name,) for name in counted.runoff(tuple(case["options"]), record=True)]
    else:
        results = list(counted.remainder())

    distinct = list(dict.fromkeys(results))
    if len(distinct) > 1 and rule["tie_rule"] is None:
        codes.add(SystemsReason.SYSTEMS_TIE_RULE_MISSING.value)
    determined = bool(distinct) and (len(distinct) == 1 or rule["tie_rule"] is not None)
    result = distinct[0] if determined else ()
    # Without a tie rule the rounds after a tie are only one of several paths,
    # even if every path elects the same option.
    one_path = determined and (rule["tie_rule"] is not None or not counted.ties)
    if case["eligible"] is None:
        codes.add(SystemsReason.SYSTEMS_ELECTORATE_UNKNOWN.value)
    return {
        "schema_version": "1.0",
        "case_id": case["case_id"],
        "case_digest": digest_object("systems.decision_case", case),
        "outcome": "DETERMINED" if determined else "UNDETERMINED",
        "reason_codes": sorted(codes),
        "result": list(result),
        "rounds": counted.rounds if one_path else counted.rounds[: _first_tie(counted)],
        "ties": counted.ties if one_path else counted.ties[:1],
        "results_under_other_tie_orders": sorted(
            list(item) for item in distinct if not determined or item != result
        ),
        "participation": {
            "participated": participated,
            "eligible": case["eligible"],
            "turnout_percent": (
                None if case["eligible"] is None else percent(participated, case["eligible"])
            ),
        },
        "shares": _shares(counted, result, participated) if one_path else {},
        "scope": case["scope"],
    } | trace


def _first_tie(counted: _Count) -> int:
    return counted.ties[0]["round"] if counted.ties else len(counted.rounds)


def _shares(counted: _Count, result: Result, participated: int) -> dict[str, str]:
    """The same count of votes over each denominator a report might use."""
    if (
        counted.rule["method"] == "BALLOT_THRESHOLD"
        or len(result) != 1
        or not counted.rounds
        or result[0] not in counted.rounds[-1]
    ):
        return {}
    last = counted.rounds[-1]
    votes = last[result[0]]
    if counted.rule["method"] == "APPROVAL":
        return {"winner_percent_of_all_ballots": percent(votes, participated)}
    return {
        "winner_percent_of_continuing": percent(votes, sum(last.values())),
        "winner_percent_of_all_ballots": percent(votes, participated),
    }
