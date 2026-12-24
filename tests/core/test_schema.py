import copy
import json
import unittest
from collections.abc import Iterator
from typing import Any

from core import bundles
from oc.core import schema
from oc.core.canonical import loads
from oc.core.errors import OcError, Reason
from oc_testing import ROOT, Case

try:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
except ImportError:
    Draft202012Validator = None

TASK = "v1/core/task.schema.json"


def valid_task() -> dict[str, Any]:
    task: dict[str, Any] = loads(bundles.build(bundles.documents())["task.json"])
    return task


def mutations(value: Any) -> Iterator[Any]:
    """Every variant with one node dropped, added to or replaced."""
    replacements: tuple[Any, ...] = (None, True, 0, -1, "", "x\n", "..", [], {}, [None])
    if isinstance(value, dict):
        yield value | {"unexpected": 1}
        for key, item in value.items():
            yield {k: v for k, v in value.items() if k != key}
            for changed in (*replacements, *mutations(item)):
                yield value | {key: changed}
    elif isinstance(value, list):
        yield value + value[:1]
        for index, item in enumerate(value):
            for changed in (*replacements, *mutations(item)):
                yield [*value[:index], changed, *value[index + 1 :]]
    elif isinstance(value, str):
        yield value + "\n"
        yield value.upper()


def accepts(value: Any, name: str) -> bool:
    try:
        schema.validate(value, name)
    except OcError:
        return False
    return True


class Schemas(Case):
    def test_every_contract_loads(self) -> None:
        names = schema.list_contracts()
        self.assertIn(TASK, names)
        for name in names:
            with self.subTest(name=name):
                schema.load_schema(name)

    def test_unsupported_keyword_is_refused(self) -> None:
        for bad in (
            {"oneOf": []},
            {"properties": {"a": {"format": "uri"}}},
            {"items": {"not": {}}},
            {"$defs": {"a": {"dependentRequired": {}}}},
        ):
            with self.subTest(bad=bad):
                self.assertReason(Reason.UNKNOWN_CONTRACT, schema._check_keywords, bad, "x")

    def test_unknown_contract_names(self) -> None:
        for name in ("v1/core/nope.schema.json", "../x", "v1/core/../core/task.schema.json"):
            self.assertReason(Reason.UNKNOWN_CONTRACT, schema.load_schema, name)

    def test_messages_do_not_quote_values(self) -> None:
        task = valid_task()
        task["purpose"] = "private-canary"
        error = self.assertReason(Reason.SCHEMA_INVALID, schema.validate, task, TASK)
        self.assertNotIn("private-canary", str(error))
        task = valid_task() | {"private-canary": 1}
        error = self.assertReason(Reason.SCHEMA_INVALID, schema.validate, task, TASK)
        self.assertNotIn("private-canary", str(error))

    def test_paths(self) -> None:
        source = valid_task()["source_refs"][0]
        name = "v1/core/source_ref.schema.json"
        for path in ("a", "a/b.c", ".well-known/x", "a..b/c", "é/ü"):
            self.assertTrue(accepts(source | {"path": path}, name), path)
        for path in ("/a", "a/", "a//b", "..", "../a", "a/../b", "./a", "a/.", "a\\b", "a\nb", ""):
            self.assertFalse(accepts(source | {"path": path}, name), path)
        for revision in ("main", "git:abc", "HEAD", "git:" + "A" * 40):
            self.assertFalse(accepts(source | {"revision": revision}, name), revision)


@unittest.skipIf(Draft202012Validator is None, "jsonschema is not installed (CI installs it)")
class AgreesWithJsonschema(Case):
    """The small validator must reach the reference implementation's verdict."""

    def setUp(self) -> None:
        names = schema.list_contracts()
        documents = [json.loads((ROOT / "contracts" / n).read_text()) for n in names]
        self.schemas = dict(zip(names, documents, strict=True))
        self.registry = Registry().with_resources(
            [(d["$id"], Resource.from_contents(d)) for d in documents]
        )

    def test_schemas_are_valid_2020_12(self) -> None:
        for name, document in self.schemas.items():
            with self.subTest(name=name):
                Draft202012Validator.check_schema(document)

    def test_same_verdict_on_mutations(self) -> None:
        reference = Draft202012Validator(self.schemas[TASK], registry=self.registry)
        total = accepted = 0
        for changed in (valid_task(), *mutations(valid_task())):
            ours = accepts(copy.deepcopy(changed), TASK)
            theirs = reference.is_valid(changed)
            # jsonschema uses Python's `$`, which accepts a final newline where
            # JSON Schema does not. There, ours may only be the stricter one.
            if "\\n" in json.dumps(changed):
                self.assertTrue(theirs or not ours, json.dumps(changed))
            else:
                self.assertEqual(ours, theirs, json.dumps(changed))
            total += 1
            accepted += ours
        self.assertGreater(total, 500)
        self.assertGreater(accepted, 0)


if __name__ == "__main__":
    unittest.main()
