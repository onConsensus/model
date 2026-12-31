"""The recorded history of one piece: who did what, and which receipts were seen."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import check_version, parse_time
from oc.core.errors import OcError, Reason
from oc.core.interfaces import HumanDecision
from oc.core.schema import validate


class Piece:
    def __init__(self, document: Any, as_of: str) -> None:
        check_version(document)
        validate(document, "v1/editorial/piece.schema.json")
        self.as_of, self._now = as_of, parse_time(as_of)
        self.slug: str = document["slug"]
        self.brief: Mapping[str, Any] | None = document["brief"]
        self.brief_digest = digest_object("editorial.brief", self.brief) if self.brief else None
        self._people = {p["identity_ref"]: p for p in document["people"]}
        if len(self._people) != len(document["people"]):
            raise OcError(Reason.DUPLICATE_ID, "a person is listed twice")
        self.contributions: list[dict[str, Any]] = document["contributions"]
        self.illustrations = {i["path"]: i["origin"] for i in document["illustrations"]}
        self.disclosures = {
            d["author_slug"]: d["reviewed_at"]
            for d in sorted(document["disclosures"], key=lambda d: str(d["reviewed_at"]))
            if self.past(d["reviewed_at"])
        }
        self.records = [r for r in document["records"] if self.past(r["at"])]
        self.observations = [o for o in document["observations"] if self.past(o["at"])]
        self._decisions = [HumanDecision(**d) for d in document["decisions"]]

    def past(self, at: str) -> bool:
        return parse_time(at) <= self._now

    def current(self, expires: str | None) -> bool:
        return expires is None or parse_time(expires) > self._now

    def decisions(self, subject_digest: str, as_of: str) -> Sequence[HumanDecision]:
        """Imported receipts, for use until the review registry (#6) is connected."""
        now = parse_time(as_of)
        mine = (d for d in self._decisions if d.subject_digest == subject_digest)
        return tuple(d for d in mine if parse_time(d.decided_at) <= now)

    def decided_elsewhere(self, decision_type: str, subject_digest: str) -> bool:
        """Whether another version of the draft was decided."""
        return any(d.decision_type == decision_type and d.subject_digest != subject_digest
                   and self.past(d.decided_at) for d in self._decisions)  # fmt: skip

    def person(self, identity_ref: str) -> str | None:
        """The person answerable for an identity, or None for a machine or a stranger.

        A second account shares the independence of the person who controls it.
        """
        found = self._people.get(identity_ref)
        if found is None or found["kind"] != "human":
            return None
        return str(found["controller"] or identity_ref)

    def authors(self) -> frozenset[str]:
        """Everyone answerable for words in the draft, also through a machine."""
        refs = {c["identity_ref"] for c in self.contributions if c["kind"] in ("outline", "text")}
        refs |= {i for i, p in self._people.items() if p["role"] == "author"}
        people = (self._people.get(ref, {}).get("controller") or ref for ref in refs)
        return frozenset(str(p) for p in people)

    def slugs(self, role: str) -> list[str]:
        return sorted(
            str(p["author_slug"])
            for p in self._people.values()
            if p["role"] == role and p["author_slug"] and p["kind"] == "human"
        )

    def identity_kind(self, identity_ref: str) -> str | None:
        value: str | None = self._people.get(identity_ref, {}).get("kind")
        return value
