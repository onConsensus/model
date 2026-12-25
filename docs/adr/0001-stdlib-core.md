# 0001: Standard library core and schema subset

**Status:** proposed for v1

The core has no runtime dependency, so it works offline from a clean checkout
and has no supply chain to review. Contracts are JSON Schema 2020-12 files.

`oc.core.schema` validates them with a small implementation of the keywords we
use. It refuses a schema that uses any other keyword, because an ignored
constraint would be a silent hole. The tests compare its verdict with the
pinned `jsonschema` package on more than 500 mutated tasks.

*Alternative:* depend on `jsonschema`. It brings compiled code and five
packages into the trusted path for features we do not need.
