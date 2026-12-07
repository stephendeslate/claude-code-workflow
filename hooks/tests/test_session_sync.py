#!/usr/bin/env python3
"""RED→GREEN tests for session-start.py sync-failure detection + recording."""
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "session_start", str(HOOKS_DIR / "session-start.py")
)
ss = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ss)

RSYNC_FAIL_LOG = """
--- 2026-06-01T10:24:00 session-start autosync ---
Local host:   evo-x2
Other host:   stephendeslate@macbook-pro
Pulling then pushing (last-write-wins on each side)…
ssh: connect to host macbook-pro.tail07f27c.ts.net port 22: Connection timed out
rsync: connection unexpectedly closed (0 bytes received so far) [Receiver]
rsync error: unexplained error (code 255) at io.c(231)
✗ rsync failed (exit 255). Last-synced marker NOT updated.
"""

OK_LOG = """
--- 2026-06-01T09:00:00 session-start autosync ---
Pulling then pushing…
✓ sync complete. Marker updated: /home/dev/.claude/.tasks-last-synced
"""


class TestSessionSync(unittest.TestCase):
    def test_classify_detects_mac_unreachable(self):
        reason = ss._classify_sync_error(RSYNC_FAIL_LOG)
        self.assertIsNotNone(reason)
        self.assertRegex(reason.lower(), r"unreachable|timed out|connect")

    def test_classify_none_on_success(self):
        self.assertIsNone(ss._classify_sync_error(OK_LOG))

    def test_record_failure_increments_and_logs(self):
        with tempfile.TemporaryDirectory() as d:
            fc = Path(d) / "failcount"
            al = Path(d) / "anomalies.log"
            n1 = ss._record_sync_failure("Mac unreachable", failcount_path=fc, anomalies_path=al)
            n2 = ss._record_sync_failure("Mac unreachable", failcount_path=fc, anomalies_path=al)
            self.assertEqual(n1, 1)
            self.assertEqual(n2, 2)
            self.assertIn("TASKS-SYNC-FAIL", al.read_text())
            self.assertEqual(fc.read_text().strip(), "2")

    def test_reset_failcount(self):
        with tempfile.TemporaryDirectory() as d:
            fc = Path(d) / "failcount"
            fc.write_text("3")
            ss._reset_sync_failcount(failcount_path=fc)
            self.assertEqual(fc.read_text().strip(), "0")


if __name__ == "__main__":
    unittest.main(verbosity=2)
