"""Verification with an established library. This package implements no cryptography.

`cryptography` is optional and only its public-key verification is used. Without
it, signatures stay at what somebody recorded.
"""

from __future__ import annotations

import importlib
from typing import Any, Protocol


class Verifier(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def version(self) -> str: ...

    @property
    def algorithms(self) -> frozenset[str]: ...

    def verify(self, algorithm: str, key: bytes, message: bytes, signature: bytes) -> bool: ...


class Ed25519Verifier:
    name = "cryptography"
    algorithms = frozenset({"Ed25519"})

    def __init__(self) -> None:
        self.version = str(importlib.import_module("cryptography").__version__)
        self._keys: Any = importlib.import_module(
            "cryptography.hazmat.primitives.asymmetric.ed25519"
        )
        self._refused: Any = importlib.import_module("cryptography.exceptions").InvalidSignature

    def verify(self, algorithm: str, key: bytes, message: bytes, signature: bytes) -> bool:
        if algorithm not in self.algorithms:
            raise ValueError("unsupported algorithm")
        try:
            self._keys.Ed25519PublicKey.from_public_bytes(key).verify(signature, message)
        except (self._refused, ValueError):  # ValueError: the key has the wrong size
            return False
        return True


def installed() -> Verifier | None:
    try:
        return Ed25519Verifier()
    except ImportError:
        return None
