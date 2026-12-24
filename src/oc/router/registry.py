"""Versioned model cards."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version, parse_time
from oc.core.errors import OcError
from oc.core.interfaces import ReviewRegistry
from oc.core.schema import validate
from oc.router.reasons import RouterReason as R

COMPLEXITY = {"low": 0, "medium": 1, "high": 2}
DECISION_TYPE = "model_qualification"


@dataclass(frozen=True, slots=True)
class ModelCard:
    data: Mapping[str, Any]
    digest: str

    @property
    def id(self) -> str:
        return str(self.data["card_id"])

    @property
    def family(self) -> str:
        return str(self.data["family"])

    @property
    def hosted(self) -> bool:
        return bool(self.data["hosting"] == "hosted")

    def missing_facts(self) -> tuple[str, ...]:
        """Identity and rights facts that must be known before any use."""
        checks = {
            "artifact.revision": self.data["artifact"]["revision"] is not None or self.hosted,
            "artifact.digest": self.data["artifact"]["digest"] is not None or self.hosted,
            "license.id": self.data["license"]["id"] is not None,
            "license.text_digest": self.data["license"]["text_digest"] is not None,
            "quantization.method": self.data["quantization"]["method"] is not None or self.hosted,
            "context_tokens": self.data["context_tokens"] is not None,
            "max_output_tokens": self.data["max_output_tokens"] is not None,
        }
        return tuple(name for name, known in checks.items() if not known)

    def cost_microusd(self, input_tokens: int, output_tokens: int) -> int | None:
        """Cost rounded up, or None if a price is unknown."""
        cost = self.data["cost"]
        prices = (
            cost["input_microusd_per_million_tokens"],
            cost["output_microusd_per_million_tokens"],
        )
        if prices[0] is None or prices[1] is None:
            return None
        total: int = prices[0] * input_tokens + prices[1] * output_tokens
        return -(-total // 1_000_000)


def qualification_subject(card: Mapping[str, Any], qualification: Mapping[str, Any]) -> str:
    """The digest a human qualification decision has to name.

    It covers the exact model, how it runs and the scope of use, so changing any
    of them withdraws the qualification. The decision's own digest is left out.
    """
    scope = {key: value for key, value in qualification.items() if key != "decision_digest"}
    bound = ("card_id", "artifact", "quantization", "runtime", "hosting", "context_tokens")
    return digest_object(
        "model_qualification", {"model": {key: card[key] for key in bound}, "scope": scope}
    )


class Registry:
    def __init__(self, document: Any) -> None:
        check_version(document)
        validate(document, "v1/router/registry.schema.json")
        self.digest = digest_object("model_registry", document)
        self.cards = tuple(
            ModelCard(card, digest_object("model_card", card))
            for card in sorted(document["cards"], key=lambda card: str(card["card_id"]))
        )
        if len({card.id for card in self.cards}) != len(self.cards):
            raise OcError(R.ROUTER_REGISTRY_INVALID, "two cards have the same card_id")
        for card in self.cards:
            check_version(card.data)
            parse_time(card.data["valid_until"], "/valid_until")

    def get(self, card_id: str) -> ModelCard | None:
        return next((card for card in self.cards if card.id == card_id), None)


def is_qualified(
    card: ModelCard,
    *,
    role: str,
    operation: str,
    complexity: str,
    reviews: ReviewRegistry,
    as_of: str,
) -> bool:
    """Whether a recorded, unexpired human decision covers this exact use.

    A qualification written on the card is only a claim until that decision is
    found, so editing the registry cannot qualify a model.
    """
    now = parse_time(as_of)
    for item in card.data["qualifications"]:
        if (
            item["role"] != role
            or operation not in item["operations"]
            or COMPLEXITY[complexity] > COMPLEXITY[item["max_complexity"]]
            or parse_time(item["expires"]) <= now
        ):
            continue
        subject = qualification_subject(card.data, item)
        for decision in reviews.decisions(subject, as_of):
            if (
                decision.receipt_digest == item["decision_digest"]
                and decision.subject_digest == subject
                and decision.decision_type == DECISION_TYPE
                and parse_time(decision.decided_at) <= now
                and (decision.expires is None or parse_time(decision.expires) > now)
            ):
                return True
    return False


def independent_families(cards: Iterable[ModelCard]) -> int:
    """How many independent opinions a set of models can give at most."""
    return len({card.family for card in cards})
