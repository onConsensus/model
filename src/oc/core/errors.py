"""Reason codes and the one exception type that crosses area boundaries."""

from __future__ import annotations

import re
from enum import StrEnum

REASON_PATTERN = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*")


class Reason(StrEnum):
    """Core reason codes. Areas define their own enum with an `<AREA>_` prefix."""

    # Request is malformed or outside the contract.
    INVALID_JSON = "INVALID_JSON"
    DUPLICATE_KEY = "DUPLICATE_KEY"
    NOT_CANONICAL = "NOT_CANONICAL"
    SCHEMA_INVALID = "SCHEMA_INVALID"
    UNSUPPORTED_VERSION = "UNSUPPORTED_VERSION"
    UNKNOWN_CONTRACT = "UNKNOWN_CONTRACT"
    INVALID_TIMESTAMP = "INVALID_TIMESTAMP"
    DUPLICATE_ID = "DUPLICATE_ID"
    PROJECT_MISMATCH = "PROJECT_MISMATCH"
    UNKNOWN_TOOL = "UNKNOWN_TOOL"
    EXTENSION_INVALID = "EXTENSION_INVALID"

    # Evidence cannot be used.
    MISSING_DIGEST = "MISSING_DIGEST"
    DIGEST_MISMATCH = "DIGEST_MISMATCH"
    SOURCE_MISSING = "SOURCE_MISSING"
    SOURCE_TOO_LARGE = "SOURCE_TOO_LARGE"
    PATH_ESCAPE = "PATH_ESCAPE"
    LOCATOR_INVALID = "LOCATOR_INVALID"
    UNKNOWN_SOURCE = "UNKNOWN_SOURCE"
    EVIDENCE_MISSING = "EVIDENCE_MISSING"
    EVIDENCE_STALE = "EVIDENCE_STALE"
    BASIS_NOT_ESTABLISHED = "BASIS_NOT_ESTABLISHED"
    AUTHORITY_UNPROVEN = "AUTHORITY_UNPROVEN"

    # Claims.
    CLAIM_UNKNOWN = "CLAIM_UNKNOWN"
    CLAIM_DISPUTED = "CLAIM_DISPUTED"
    CLAIM_WITHDRAWN = "CLAIM_WITHDRAWN"

    # Policy.
    POLICY_REVISION_MISMATCH = "POLICY_REVISION_MISMATCH"
    RIGHTS_DENIED = "RIGHTS_DENIED"
    RIGHTS_UNKNOWN = "RIGHTS_UNKNOWN"
    TOOL_NOT_REQUESTED = "TOOL_NOT_REQUESTED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"

    # The service behind an interface is not there. Never treated as success.
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    CHECK_NOT_RUN = "CHECK_NOT_RUN"


class OcError(Exception):
    """A structured refusal.

    `detail` is shown to users and written to receipts, so it must describe the
    problem without quoting the offending value: that value may be private.
    """

    def __init__(self, code: StrEnum, detail: str, *, where: str = "") -> None:
        super().__init__(f"{code.value}: {detail}" + (f" at {where}" if where else ""))
        self.code = code
        self.detail = detail
        self.where = where

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code.value, "detail": self.detail, "where": self.where}
