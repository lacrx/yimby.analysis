#!/usr/bin/env python3
"""A cached month summary is reused only while its digests are unchanged.

Seen 2026-12: month-cache files were reused whenever they existed, so a corrected
digest could never change the executive summary built from it.

    python3 -m unittest discover -s tests -v
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "analysis"))

import executive_summaries as es  # noqa: E402

FEB = {"month": "2026-02", "_source_hash": "aaa", "votes": []}
FEB_FIXED = {"month": "2026-02", "_source_hash": "bbb", "votes": []}


class MonthCache(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.calls = []

        def fake_summary(chunk, year):
            self.calls.append([d["_source_hash"] for d in chunk])
            return "x" * 200

        patches = [mock.patch.object(es, "_month_cache_dir", lambda: self.tmp),
                   mock.patch.object(es, "summarize_month_chunk", fake_summary)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_year(self, digests):
        regenerated = []
        es.summarize_year_monthly(2026, digests, regenerated)
        return regenerated

    def test_unchanged_digest_reuses_cache(self):
        self.assertEqual(self.run_year([FEB]), ["2026-02"])
        self.assertEqual(self.run_year([FEB]), [])
        self.assertEqual(len(self.calls), 1)

    def test_changed_digest_regenerates(self):
        self.run_year([FEB])
        self.assertEqual(self.run_year([FEB_FIXED]), ["2026-02"])
        self.assertEqual(self.calls[-1], ["bbb"])

    def test_cache_without_inputs_record_is_stale(self):
        (self.tmp / "2026-2026-02.md").write_text("old summary " * 20)
        self.assertEqual(self.run_year([FEB]), ["2026-02"])


class VoteDates(unittest.TestCase):
    def test_recounted_vote_carries_its_cast_date(self):
        rec = {"date": "2026-02-05", "votes": [
            {"item": "Resolution 23-R0718-1: 86 du/acre density cap", "result": "approved 3-2",
             "meeting_date": "2023-11-01"},
            {"item": "Item 31: downtown density target", "result": "approved 5-0",
             "meeting_date": "2026-02-05"}]}
        text = es.format_records_for_prompt([rec])
        self.assertIn("approved 3-2 [cast 2023-11-01]", text)
        self.assertNotIn("[cast 2026-02-05]", text)


if __name__ == "__main__":
    unittest.main()
