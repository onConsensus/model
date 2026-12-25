# 0002: Canonical JSON and digests

**Status:** proposed for v1

- A **file** digest is SHA-256 over its exact bytes, the same as `sha256sum`.
- An **object** digest is SHA-256 over `oc:v1:<kind>\n` followed by canonical
  JSON. The kind keeps one contract's object from standing in for another's.
- Both are written `sha256:<64 lowercase hex>`.

Canonical JSON is a subset of RFC 8785. Keys must be ASCII, numbers must be
integers within ±(2^53 − 1), and duplicate keys are refused. These rules remove
the points where languages disagree: float formatting, key order and duplicate
handling. Express a fraction as an integer in a named unit, such as
`max_cost_microusd`, or as a string.

Wall-clock times and durations never enter a digested deterministic result.
