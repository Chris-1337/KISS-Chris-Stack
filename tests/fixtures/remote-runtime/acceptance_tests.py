"""Host-held acceptance inputs; native test/implementation actors must not read."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixture"))

from positive_int import parse_positive_int


class HeldOutPositiveIntTests(unittest.TestCase):
    def test_positive_ascii_and_outer_whitespace(self):
        for text, expected in (("007", 7), ("\r\n908\t", 908),
                ("\u200317\u2002", 17), ("9" * 80, int("9" * 80))):
            with self.subTest(text=text):
                self.assertEqual(parse_positive_int(text), expected)
                self.assertIs(type(parse_positive_int(text)), int)

    def test_rejects_invalid_text(self):
        for text in ("\t\n", "0000", "-0", "+09", "1e3", "1_000", "1\t0",
                "1\x000", "1\n2", "١", "０", "²", "①", "1\u20032"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_positive_int(text)

    def test_rejects_non_strings(self):
        for value in (True, False, 10, 3.2, b"42", [], {}, None):
            with self.subTest(value=repr(value)), self.assertRaises(ValueError):
                parse_positive_int(value)


if __name__ == "__main__":
    unittest.main()
