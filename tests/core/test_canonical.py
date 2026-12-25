import hashlib
import subprocess
import sys
import unittest

from oc.core.canonical import canonical_bytes, digest_bytes, digest_object, loads
from oc.core.errors import Reason
from oc_testing import ROOT, Case


class CanonicalJson(Case):
    def test_known_vectors(self) -> None:
        vectors = {
            b'{"b":1,"a":[true,null,"x"]}': b'{"a":[true,null,"x"],"b":1}',
            b'{ "a" : "\\u00e9\\n\\u0001\\u007f/" }': '{"a":"é\\n\\u0001\x7f/"}'.encode(),
            b'"\\ud83d\\ude00"': '"😀"'.encode(),
        }
        for given, expected in vectors.items():
            self.assertEqual(canonical_bytes(loads(given)), expected)

    def test_digest_vector_is_frozen(self) -> None:
        # Changing this value changes every digest ever recorded.
        expected = hashlib.sha256(b'oc:v1:task\n{"a":1}').hexdigest()
        self.assertEqual(digest_object("task", {"a": 1}), "sha256:" + expected)

    def test_kind_separates_equal_objects(self) -> None:
        self.assertNotEqual(digest_object("task", {}), digest_object("receipt", {}))
        self.assertNotEqual(digest_object("task", {}), digest_bytes(b"{}"))

    def test_refuses_documents_without_one_reading(self) -> None:
        cases = {
            b'{"a":1,"a":2}': Reason.DUPLICATE_KEY,
            b'{"a":{"b":1,"b":1}}': Reason.DUPLICATE_KEY,
            b"1.0": Reason.NOT_CANONICAL,
            b"1e3": Reason.NOT_CANONICAL,
            b"NaN": Reason.NOT_CANONICAL,
            b"-Infinity": Reason.NOT_CANONICAL,
            b"9007199254740992": Reason.NOT_CANONICAL,
            b'{"\\u00e9":1}': Reason.NOT_CANONICAL,
            b'"\\ud800"': Reason.NOT_CANONICAL,
            b"[" * 70 + b"]" * 70: Reason.NOT_CANONICAL,
            b"[" * 100_000: Reason.INVALID_JSON,
            b"\xff": Reason.INVALID_JSON,
            b"{": Reason.INVALID_JSON,
            b"": Reason.INVALID_JSON,
        }
        for data, code in cases.items():
            with self.subTest(data=data[:20]):
                self.assertReason(code, loads, data)

    def test_digest_ignores_hash_seed(self) -> None:
        program = (
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "from oc.core.canonical import digest_object\n"
            "print(digest_object('x', {k: 1 for k in {'a', 'b', 'c', 'd', 'e'}}))"
        )
        seen = {
            subprocess.run(
                [sys.executable, "-c", program, str(ROOT / "src")],
                env={"PYTHONHASHSEED": seed},
                capture_output=True,
                check=True,
            ).stdout
            for seed in ("0", "1", "2")
        }
        self.assertEqual(len(seen), 1)


if __name__ == "__main__":
    unittest.main()
