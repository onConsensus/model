# 0003: Versions and compatibility

**Status:** proposed for v1

Every document has `schema_version` as `major.minor`. This build reads `1.0`.

- **Unknown major:** refused with `UNSUPPORTED_VERSION`.
- **Newer minor:** also refused. An unknown member might be a restriction, and
  ignoring it would weaken the request.
- **Adding an optional member or an enum value** is a minor change. Readers
  must then accept every older minor of the same major.
- **Removing, renaming, tightening or changing the meaning** of a member is a
  major change. It gets a new `contracts/v2/` directory. `v1` files stay.
- **Reason codes** are never reused for another meaning.
