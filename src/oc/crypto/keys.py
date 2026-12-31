"""Key histories: what a key's recorded events say about one point in time."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import check_version, parse_time
from oc.core.errors import OcError, Reason
from oc.core.schema import validate
from oc.crypto.reasons import CryptoReason


def _invalid(detail: str, where: str) -> OcError:
    return OcError(CryptoReason.CRYPTO_HISTORY_INVALID, detail, where=where)


class KeyHistory:
    def __init__(self, document: Any) -> None:
        check_version(document)
        validate(document, "v1/crypto/key_history.schema.json")
        self.document = document
        self.digest = digest_object("key_history", document)
        self.known_until = parse_time(document["known_until"], "/known_until")
        self.keys: dict[str, Key] = {}
        for index, item in enumerate(document["keys"]):
            where = f"/keys/{index}"
            if item["key_id"] in self.keys:
                raise OcError(Reason.DUPLICATE_ID, "key listed twice", where=where)
            if any(
                item["public_key_digest"] == other.data["public_key_digest"]
                for other in self.keys.values()
            ):
                # Two names would split one key's events between them.
                raise _invalid("one public key has two names", where)
            self.keys[item["key_id"]] = Key(item, self.known_until, where)


class Key:
    def __init__(self, data: Mapping[str, Any], known_until: dt.datetime, where: str) -> None:
        self.data = data
        self.known_until = known_until
        self.public_key = None
        if data["public_key"] is not None:
            if len(data["public_key"]) % 2:
                raise _invalid("the public key is not whole bytes", f"{where}/public_key")
            self.public_key = bytes.fromhex(data["public_key"])
            if digest_bytes(self.public_key) != data["public_key_digest"]:
                raise _invalid("the public key has another digest", f"{where}/public_key_digest")
        self.events: dict[str, Mapping[str, Any]] = {}
        self.times: dict[str, dt.datetime | None] = {}
        for index, event in enumerate(data["events"]):
            self._add(event, f"{where}/events/{index}")
        start = self.times.get("ACTIVATED")
        for kind, at in self.times.items():
            if start is not None and at is not None and at < start:
                raise _invalid(f"{kind} comes before ACTIVATED", f"{where}/events")

    def _add(self, event: Mapping[str, Any], where: str) -> None:
        kind = event["kind"]
        if kind in self.events:
            raise _invalid("an event kind is listed twice", where)
        if kind != "REVOKED" and event["cause"] is not None:
            raise _invalid("only a revocation has a cause", where)
        at = None if event["at"] is None else parse_time(event["at"], f"{where}/at")
        if kind != "EXPIRES" and at is not None and at > self.known_until:
            raise _invalid("the event is later than the history", where)
        self.events[kind] = event
        self.times[kind] = at

    def supports(self) -> list[Mapping[str, str] | None]:
        """The files behind every event. A key without events has nothing behind it."""
        return [event["support"] for event in self.events.values()] or [None]

    def state_at(
        self, moment: dt.datetime | None, basis: str, *, earliest: dt.datetime | None = None
    ) -> tuple[str, list[str]]:
        """Assess the key throughout an independently recorded signing window."""
        if moment is None or basis != "INDEPENDENT":
            return "UNKNOWN", [CryptoReason.CRYPTO_SIGNING_TIME_UNPROVEN]
        codes: set[str] = set()
        for kind, state, code in (
            ("COMPROMISED", "COMPROMISED", CryptoReason.CRYPTO_KEY_COMPROMISED),
            ("REVOKED", "REVOKED", CryptoReason.CRYPTO_KEY_REVOKED),
            ("EXPIRES", "EXPIRED", CryptoReason.CRYPTO_KEY_EXPIRED),
        ):
            ending = self.times.get(kind)
            if ending is not None and earliest is not None and earliest >= ending:
                return state, [code]
            if ending is not None and moment >= ending:
                codes.add(CryptoReason.CRYPTO_KEY_STATE_AT_SIGNING_UNKNOWN)
        start = self.times.get("ACTIVATED")
        if start is not None and moment < start:
            return "NOT_YET_VALID", [CryptoReason.CRYPTO_KEY_NOT_YET_VALID]
        if start is None or None in self.times.values():
            codes.add(CryptoReason.CRYPTO_EVENT_TIME_UNKNOWN)
        if "REVOKED" in self.events:
            cause = self.events["REVOKED"]["cause"]
            if cause in (None, "UNKNOWN"):
                codes.add(CryptoReason.CRYPTO_REVOCATION_CAUSE_UNKNOWN)
            if cause == "COMPROMISE" and "COMPROMISED" not in self.events:
                codes.add(CryptoReason.CRYPTO_EVENT_TIME_UNKNOWN)
        if earliest is None or (start is not None and earliest < start):
            codes.add(CryptoReason.CRYPTO_SIGNING_TIME_UNPROVEN)
        if moment > self.known_until:
            codes.add(CryptoReason.CRYPTO_HISTORY_ENDS_EARLY)
        return ("UNKNOWN", sorted(codes)) if codes else ("VALID", [])
