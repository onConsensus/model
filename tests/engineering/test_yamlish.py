import unittest
from typing import Any

from oc.engineering.yamlish import Node, parse
from oc_testing import Case


def plain(node: Node) -> Any:
    if isinstance(node.value, dict):
        return {key: plain(value) for key, value in node.value.items()}
    return [plain(v) for v in node.value] if isinstance(node.value, list) else node.value


class Yaml(Case):
    def test_values(self) -> None:
        for text, expected in (
            ("a: 1 # note\nb: 'it''s'\nc: \"x\\ty\"\n", {"a": "1", "b": "it's", "c": "x\ty"}),
            ("a:\n- x\n- y: 1\n  z: 2\n", {"a": ["x", {"y": "1", "z": "2"}]}),
            ("- - a\n  - b\n- c\n", [["a", "b"], "c"]),
            ("a: [x, 'y, z']\nb: {k: v}\nc: []\n", {"a": ["x", "y, z"], "b": {"k": "v"}, "c": []}),
            ("a: one\n  two\nb:\nc: http://x.test/#y\n",
             {"a": "one two", "b": None, "c": "http://x.test/#y"}),
            ("a: |\n  one\n    two\n\n  three\nb: >-\n  x\n  y\n",
             {"a": "one\n  two\n\nthree", "b": "x y"}),
            ("---\n\"a b\": 1\n'on':\n  push:\n", {"a b": "1", "on": {"push": None}}),
            ("", None),
        ):  # fmt: skip
            with self.subTest(text=text):
                self.assertEqual(plain(parse(text)), expected)

    def test_lines(self) -> None:
        node = parse("a:\n  # note\n  b: |\n\n    x\nc:\n  - d\n", first_line=10)
        self.assertEqual(node.get("a", "b").line, 13)  # type: ignore[union-attr]
        self.assertEqual(node.get("c").nodes()[0].line, 16)  # type: ignore[union-attr]

    def test_refused_rather_than_guessed(self) -> None:
        for text in (
            "--- {}\n",
            "a: 1\na: 2\n", "a: &x 1\n", "a: *x\n", "<<: {b: c}\n", "a: !tag 1\n", "a: [x, [y]]\n",
            "a: 'open\n", "a: [x\n", "\ta: 1\n", "a: 1\n  b: 2\n", "a:\n    b: 1\n  c: 2\n",
            "a: |2\n  x\n", 'a: "\\q"\n', "a: 1\n- b\n",
        ):  # fmt: skip
            with self.subTest(text=text):
                self.assertReason("ENGINEERING_YAML_UNSUPPORTED", parse, text)


if __name__ == "__main__":
    unittest.main()
