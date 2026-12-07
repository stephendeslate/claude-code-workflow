#!/usr/bin/env python3
"""RED→GREEN tests for usage_log.py (shared telemetry writer)."""
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOOKS_DIR))


class TestUsageLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        os.environ["CLAUDE_USAGE_DB"] = self.tmp.name

    def tearDown(self):
        os.unlink(self.tmp.name)
        os.environ.pop("CLAUDE_USAGE_DB", None)

    def _rows(self):
        conn = sqlite3.connect(self.tmp.name)
        try:
            cur = conn.execute(
                "SELECT tool_name, outcome, detail, success FROM tool_calls ORDER BY id"
            )
            return cur.fetchall()
        finally:
            conn.close()

    def test_log_event_writes_outcome_and_detail(self):
        import usage_log

        usage_log.log_event("Edit", outcome="deny", detail="locked-by:abc123")
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], ("Edit", "deny", "locked-by:abc123", 0))

    def test_log_event_defaults_success(self):
        import usage_log

        usage_log.log_event("ltranscribe", detail="lecture.mp3:txt")
        tool, outcome, detail, success = self._rows()[0]
        self.assertEqual(outcome, "success")
        self.assertEqual(success, 1)
        self.assertEqual(detail, "lecture.mp3:txt")

    def test_migrates_legacy_table_missing_new_columns(self):
        # Simulate the OLD schema (no outcome/detail columns).
        conn = sqlite3.connect(self.tmp.name)
        conn.executescript(
            """
            CREATE TABLE tool_calls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL, session_id TEXT, transcript TEXT,
                cwd TEXT, event TEXT, tool_name TEXT,
                input_bytes INTEGER, output_bytes INTEGER, success INTEGER
            );
            """
        )
        conn.execute(
            "INSERT INTO tool_calls (ts, tool_name, success) VALUES (1, 'Read', 1)"
        )
        conn.commit()
        conn.close()

        import importlib
        import usage_log
        importlib.reload(usage_log)
        usage_log.log_event("Agent", outcome="success", detail="reviewer")

        cols = {
            r[1]
            for r in sqlite3.connect(self.tmp.name).execute(
                "PRAGMA table_info(tool_calls)"
            )
        }
        self.assertIn("outcome", cols)
        self.assertIn("detail", cols)
        # legacy row preserved, new row present
        rows = self._rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][:3], ("Agent", "success", "reviewer"))

    def test_never_raises_on_bad_db(self):
        os.environ["CLAUDE_USAGE_DB"] = "/nonexistent-dir/cannot/create.db"
        import importlib
        import usage_log
        importlib.reload(usage_log)
        # must swallow all errors — telemetry must never break a real tool call
        usage_log.log_event("Edit", outcome="deny")


if __name__ == "__main__":
    unittest.main(verbosity=2)
