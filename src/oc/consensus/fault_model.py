"""Check whether the declared faults and memberships fit the trace profile."""

from __future__ import annotations

from dataclasses import dataclass

from oc.consensus.profiles import Family, FaultRule
from oc.consensus.reasons import ConsensusReason as Code
from oc.consensus.trace import Configuration, Trace


@dataclass(frozen=True, slots=True)
class Gap:
    code: Code
    detail: str
    needs: str
    position: int | None = None


def check(trace: Trace) -> tuple[list[Gap], int | None]:
    rule = trace.profile.fault_rule
    if rule is FaultRule.INCLUSION_ONLY:
        return [], None

    gaps = []
    model, bound = trace.model["fault_model"], trace.model["max_faulty"]
    if model is None:
        gaps.append(
            Gap(
                Code.CONSENSUS_FAULT_MODEL_UNKNOWN,
                "The fault model is missing.",
                "the declared fault model",
            )
        )
    elif model != rule.model:
        gaps.append(
            Gap(
                Code.CONSENSUS_FAULT_MODEL_UNSUPPORTED,
                f"The profile requires {rule.model}, but the trace declares {model}.",
                "a trace recorded under the profile's supported fault model",
            )
        )
    if bound is None:
        gaps.append(
            Gap(
                Code.CONSENSUS_FAULT_BOUND_UNKNOWN,
                "The fault bound is missing.",
                "the maximum faulty member count or voting weight",
            )
        )

    initial = trace.initial
    if initial is None:
        gaps.append(
            Gap(
                Code.CONSENSUS_MEMBERSHIP_UNKNOWN,
                "The initial membership is missing.",
                "the voting membership at the start of the trace",
            )
        )
        return gaps, None

    configurations: list[tuple[int | None, Configuration]] = [(None, initial)]
    for event_position, event in enumerate(trace.events):
        config = Configuration.from_dict(event.get("configuration"))
        if config is not None:
            configurations.append((event_position, config))

    limits: list[tuple[int, int | None]] = []
    unsupported_membership = False
    for position, config in configurations:
        if not _supported_membership(trace, initial, config):
            if not unsupported_membership:
                gaps.append(
                    Gap(
                        Code.CONSENSUS_MEMBERSHIP_UNSUPPORTED,
                        "The membership or voting weights differ from what the profile supports.",
                        "a supported voting configuration at this event",
                        position,
                    )
                )
                unsupported_membership = True
            continue
        # A joint configuration needs each voting group to meet the bound.
        limits.extend(
            (rule.maximum(config.weight(group)), position)
            for group in (config.voters, config.outgoing)
            if group
        )

    if not limits:
        return gaps, None
    maximum, at = min(limits, key=lambda limit: limit[0])
    if bound is not None and bound > maximum:
        gaps.append(
            Gap(
                Code.CONSENSUS_FAULT_BOUND_UNSUPPORTED,
                f"The declared fault bound {bound} exceeds the profile limit {maximum}.",
                "a supported fault bound and the corresponding membership",
                at,
            )
        )
    return gaps, maximum


def _supported_membership(trace: Trace, initial: Configuration, config: Configuration) -> bool:
    weighted = trace.profile.fault_rule is FaultRule.BYZANTINE_WEIGHT
    if not weighted and config.weights and any(weight != 1 for weight in config.weights.values()):
        return False
    if trace.profile.family is Family.LOG:
        return True
    return (
        not config.outgoing
        and config.voters == initial.voters
        and all(config.weight({voter}) == initial.weight({voter}) for voter in config.voters)
    )
