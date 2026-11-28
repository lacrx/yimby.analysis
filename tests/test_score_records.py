#!/usr/bin/env python3
"""detect_ambiguities reads key_quotes in both shapes the watchdog has written.

Newer extractions store {"speaker", "quote"}; older ones a plain string. The dict
shape crashed the whole scoring run on 2026-11-28.

    python3 -m unittest discover -s tests -v
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "analysis"))

import score_records as s  # noqa: E402

HOUSING = [{"type": "density", "description": "50 units", "outcome": "approved"}]


class KeyQuoteShapes(unittest.TestCase):
    def _types(self, quotes):
        record = {"housing_items": HOUSING, "key_quotes": quotes}
        return [a["type"] for a in s.detect_ambiguities(record)]

    def test_string_quote(self):
        self.assertIn("dogwhistle", self._types(["It would change neighborhood character."]))

    def test_dict_quote(self):
        quote = {"speaker": "Resident", "quote": "It would change neighborhood character."}
        self.assertIn("dogwhistle", self._types([quote]))

    def test_dict_without_quote_text(self):
        self.assertEqual(self._types([{"speaker": "Resident"}]), [])


if __name__ == "__main__":
    unittest.main()
