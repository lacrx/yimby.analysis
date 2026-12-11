#!/usr/bin/env python3
"""The year summary reads a lean quarterly ledger, cached on its exact input.

Seen 2026-12: the month step sent the multi-agency digest, truncated at 150k chars
in 72 of 137 months, so votes (4% of the text) competed with quotes, litigation
listings and warrants for what survived the cut.

    python3 -m unittest discover -s tests -v
"""

import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "analysis"))

import executive_summaries as es  # noqa: E402


def meeting(d, **kw):
    return {"date": d, "body": "City Council", "agency": "City of Oceanside",
            "procedural_only": False, **kw}


FEB = meeting("2026-02-04", votes=[{"item": "Rezone 12 acres for housing", "result": "approved 4-1",
                                    "no": ["Weiss"]}])
FEB_FIXED = meeting("2026-02-04", votes=[{"item": "Rezone 12 acres for housing", "result": "approved 3-2",
                                          "no": ["Weiss", "Sanchez"]}])


class LedgerLines(unittest.TestCase):
    def test_noise_is_dropped_and_signal_kept(self):
        rec = meeting(
            "2026-06-24",
            votes=[{"item": "Approve 547-unit Transit Center housing", "result": "approved 5-0"},
                   {"item": "Final Map T22-00005 for Pacifica Townhomes", "result": "approved 5-0"},
                   {"item": "Proclaim Arbor Day", "result": "approved 5-0"}],
            housing_items=[
                {"item_id": "item-9", "type": "density", "description": "810 Mission", "units": 206,
                 "outcome": "approved"},
                {"type": "state_compliance", "description": "Program 11 background", "outcome": "discussed"}],
            fiscal_items=[{"description": "Warrant register", "amount": 16_000_000},
                          {"description": "Affordable housing loan", "amount": 2_000_000},
                          {"description": "Affordable housing webinar", "amount": 800},
                          {"description": "Uniform allowance for current staff", "amount": 500_000}],
            legal_flags=["Pending litigation: Smith v. City", "Density bonus waiver under Gov. Code 65915",
                         "Requires Clean Water Act 404 permit"],
            council_positions=[{"member": "Joyce", "action": "moved", "on": "housing item"},
                               {"member": "Robinson", "action": "spoke for", "on": "rezone for housing"},
                               {"member": "Weiss", "action": "voted no", "on": "housing item"}],
            key_quotes=["a long quote"], public_comments=["a comment"])
        text = es.format_ledger([rec])
        for kept in ("547-unit", "Pacifica Townhomes", "Robinson spoke for", "810 Mission (206 units)", "Affordable housing loan ($2,000,000)",
                     "65915", "Weiss voted no"):
            self.assertIn(kept, text)
        for dropped in ("Arbor Day", "Program 11", "Warrant", "webinar", "Uniform", "Smith v.",
                        "404", "Joyce moved", "quote", "comment"):
            self.assertNotIn(dropped, text)

    def test_unverified_fact_is_marked(self):
        r = meeting("2026-03-02", votes=[{"item": "Approve 40-unit apartment project",
                                          "result": "approved 5-0", "yes": ["Weiss"],
                                          "_unverified": ["names"]}],
                    housing_items=[{"item_id": "7", "type": "permit", "units": 294,
                                    "description": "Apartments", "_unverified": ["units"],
                                    "_reader": "wrong item: 294 is the next project"}])
        text = es.format_ledger([r])
        self.assertIn("approved 5-0 [unverified: names]", text)
        self.assertIn("[unverified: units, reread says wrong item: 294 is the next project]", text)

    def test_contested_vote_names_both_sides(self):
        v = {"item": "Rezone corridor for housing", "result": "approved 3-2",
             "yes": ["Joyce", "Keim", "Robinson"], "no": ["Weiss", "Sanchez"]}
        text = es.format_ledger([meeting("2026-03-04", votes=[v])])
        self.assertIn("(yes: Joyce, Keim, Robinson) (no: Weiss, Sanchez)", text)

    def test_discussed_project_kept_when_record_has_no_item_ids(self):
        pc = meeting("2025-06-23", body="Planning Commission", housing_items=[
            {"type": "density", "description": "D23-00009 six-story mixed use", "units": 77,
             "outcome": "discussed"},
            {"type": "zoning", "description": "general background", "outcome": "discussed"}])
        text = es.format_ledger([pc])
        self.assertIn("D23-00009", text)
        self.assertNotIn("general background", text)

    def test_recounted_vote_kept_only_when_its_meeting_is_missing(self):
        old = {"item": "86 du/acre density cap", "result": "approved 3-2", "meeting_date": "2023-11-01"}
        alone = es.format_ledger([meeting("2026-02-05", votes=[old])])
        self.assertIn("approved 3-2 [cast 2023-11-01]", alone)
        both = es.format_ledger([meeting("2026-02-05", votes=[old]), meeting("2023-11-01")])
        self.assertNotIn("[cast 2023-11-01]", both)

    def test_quarters_and_split(self):
        recs = [meeting("2026-01-07", votes=FEB["votes"]), meeting("2026-04-01", votes=FEB["votes"])]
        self.assertEqual([q for q, _ in es.ledger_chunks(recs)], ["2026-Q1", "2026-Q2"])
        many = [meeting(f"2026-01-{d:02d}", votes=FEB["votes"]) for d in range(1, 29)]
        parts = es.ledger_chunks(many, max_chars=500)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(t) <= 500 for _, t in parts))
        self.assertEqual(parts[0][0], "2026-Q1-part1")


class CityLoader(unittest.TestCase):
    def test_one_city_finished_months_only(self):
        tmp = Path(tempfile.mkdtemp())
        for name, rec in {"a": meeting("2026-11-18"), "b": meeting("2026-12-01"),
                          "c": dict(meeting("2026-11-04"), agency="City of Carlsbad"),
                          "d": meeting("unknown")}.items():
            (tmp / f"{name}.json").write_text(json.dumps(rec))
        with mock.patch.object(es, "MERGED_DIR", tmp):
            by_year = es.load_city_meetings_by_year("Oceanside", today=date(2026, 12, 2))
        self.assertEqual([r["date"] for r in by_year[2026]], ["2026-11-18"])


class LedgerCache(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.calls = []

        def fake_summary(label, text):
            self.calls.append(text)
            return "x" * 200

        patches = [mock.patch.object(es, "_ledger_cache_dir", lambda: self.tmp),
                   mock.patch.object(es, "summarize_ledger_chunk", fake_summary)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_year(self, records):
        regenerated = []
        es.summarize_year_ledger(2026, records, regenerated)
        return regenerated

    def test_unchanged_input_reuses_cache(self):
        self.assertEqual(self.run_year([FEB]), ["2026-Q1"])
        self.assertEqual(self.run_year([FEB]), [])
        self.assertEqual(len(self.calls), 1)

    def test_changed_line_regenerates(self):
        self.run_year([FEB])
        self.assertEqual(self.run_year([FEB_FIXED]), ["2026-Q1"])
        self.assertIn("Sanchez", self.calls[-1])

    def test_noise_only_change_costs_no_call(self):
        self.run_year([FEB])
        self.assertEqual(self.run_year([dict(FEB, key_quotes=["new quote"])]), [])

    def test_cache_without_inputs_record_is_stale(self):
        (self.tmp / "2026-Q1.md").write_text("old summary " * 20)
        self.assertEqual(self.run_year([FEB]), ["2026-Q1"])


class Propagation(unittest.TestCase):
    """A changed chunk rewrites its year summary and the overall summary; nothing else."""

    def setUp(self):
        self.out = Path(tempfile.mkdtemp())
        self.data = {2025: [dict(FEB, date="2025-02-04")], 2026: [FEB]}
        self.year_calls, self.overall_calls = [], []
        patches = [
            mock.patch.object(es, "OUTPUT_DIR", self.out),
            mock.patch.object(es, "load_city_meetings_by_year",
                              lambda city: {y: list(d) for y, d in self.data.items()}),
            mock.patch.object(es, "summarize_ledger_chunk", lambda label, text: "m" * 200),
            mock.patch.object(es, "combine_year_summary",
                              lambda year, s: self.year_calls.append(year) or "y" * 300),
            mock.patch.object(es, "create_overall_summary",
                              lambda s: self.overall_calls.append(sorted(s)) or "o" * 600),
            mock.patch.object(es, "load_scored_records", lambda: {}),
            mock.patch.object(es, "load_etrakit_stats", lambda yr, city=None: {}),
            mock.patch.object(es, "load_downtown_apr_stats", lambda city=None: {}),
            mock.patch.object(sys, "argv", ["executive_summaries.py"]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_only_the_changed_year_and_overall_regenerate(self):
        es.main()
        self.assertEqual((self.year_calls, len(self.overall_calls)), ([2025, 2026], 1))
        es.main()  # nothing changed
        self.assertEqual((self.year_calls, len(self.overall_calls)), ([2025, 2026], 1))
        self.data[2026] = [FEB_FIXED]
        es.main()
        self.assertEqual((self.year_calls, len(self.overall_calls)), ([2025, 2026, 2026], 2))


class LedgerModel(unittest.TestCase):
    def test_ledger_call_uses_sonnet_and_no_knowledge_context(self):
        seen = {}
        with mock.patch.object(es, "call_claude", lambda prompt, **kw: seen.update(kw) or "ok"):
            es.summarize_ledger_chunk("2026-Q1", "VOTE: x")
        self.assertEqual((seen["model"], seen["system"]), ("sonnet", ""))

    def test_command_passes_model(self):
        from civic_utils import claude_p_command
        cmd, _ = claude_p_command(model="sonnet")
        self.assertEqual(cmd[cmd.index("--model") + 1], "sonnet")
        self.assertNotIn("--model", claude_p_command()[0])


class OverallStale(unittest.TestCase):
    def test_a_newer_year_summary_makes_the_overall_stale(self):
        import os
        with tempfile.TemporaryDirectory() as d, mock.patch.object(es, "OUTPUT_DIR", Path(d)):
            year, overall = Path(d, "executive-summary-2026.md"), Path(d, "executive-summary-full.md")
            year.write_text("y")
            overall.write_text("o")
            os.utime(year, (100, 100))
            os.utime(overall, (200, 200))
            self.assertFalse(es.overall_is_stale(overall))
            os.utime(year, (300, 300))
            self.assertTrue(es.overall_is_stale(overall))


if __name__ == "__main__":
    unittest.main()
