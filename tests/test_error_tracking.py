#!/usr/bin/env python3
"""A failed claude -p call is one GlitchTip event per kind, grouped by script and kind.

    python3 -m unittest discover -s tests -v
"""

import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))

import civic_utils  # noqa: E402


class ErrorTracking(unittest.TestCase):
    def setUp(self):
        civic_utils._reported.clear()

    def test_without_dsn_a_failure_sends_nothing(self):
        with mock.patch.object(civic_utils, "ERROR_TRACKING", False), \
             mock.patch.dict(sys.modules, {"sentry_sdk": None}):
            civic_utils.report_failure("claude -p timeout", "300s")
        self.assertEqual(civic_utils._reported, set())

    def test_timeouts_send_one_event_with_a_stable_fingerprint(self):
        """Runs the real SDK, so a renamed scope API fails here instead of silently."""
        try:
            import sentry_sdk
            from sentry_sdk.transport import Transport
        except ImportError:
            self.skipTest("sentry-sdk not installed")

        events = []

        class Capture(Transport):
            def capture_envelope(self, envelope):
                events.extend(i.payload.json for i in envelope.items if i.type == "event")

        sentry_sdk.init(dsn="http://k@127.0.0.1:9/5", transport=Capture(), default_integrations=False)
        timeout = subprocess.TimeoutExpired(["claude"], 300)
        try:
            with mock.patch.object(civic_utils, "ERROR_TRACKING", True), \
                 mock.patch.object(civic_utils.subprocess, "run", side_effect=timeout), \
                 mock.patch.object(sys, "argv", ["score_records.py"]):
                for _ in range(3):
                    self.assertIsNone(civic_utils._run_claude_p(["claude"], {}, "p", 1, 300))
            sentry_sdk.flush(2)
        finally:
            sentry_sdk.init(dsn=None)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["fingerprint"],
                         ["analysis_failed", "score_records.py", "claude -p timeout"])


if __name__ == "__main__":
    unittest.main()
