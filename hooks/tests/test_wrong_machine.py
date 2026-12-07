#!/usr/bin/env python3
"""Smoke test: wrong-machine blocks a Mac-only cmd on Linux AND logs a deny row."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = HOOKS_DIR / "wrong-machine.py"


class TestWrongMachine(unittest.TestCase):
    def setUp(self):
        self.db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db.close()
        sys.path.insert(0, str(HOOKS_DIR))
        os.environ["CLAUDE_USAGE_DB"] = self.db.name
        import importlib, usage_log
        importlib.reload(usage_log)
        usage_log.migrate()

    def tearDown(self):
        os.unlink(self.db.name)

    def test_block_path_runs_on_current_platform(self):
        # Exercises the REAL block path on whatever host runs the test (no skip),
        # so a regression in the deny path (e.g. a NameError) can't hide on one OS.
        env = dict(os.environ, CLAUDE_USAGE_DB=self.db.name)
        env.pop("CLAUDE_WRONG_MACHINE_BYPASS", None)
        cmd = "rocm-smi" if sys.platform == "darwin" else "xcrun simctl list"
        evt = {"tool_name": "Bash", "tool_input": {"command": cmd},
               "session_id": "s1", "cwd": "/tmp"}
        p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(evt),
                           text=True, capture_output=True, env=env)
        self.assertEqual(p.returncode, 2, f"block path did not exit 2: {p.stderr}")
        self.assertNotIn("Traceback", p.stderr)  # deny path must not crash
        n = sqlite3.connect(self.db.name).execute(
            "SELECT count(*) FROM tool_calls WHERE outcome='deny'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_block_logs_deny(self):
        env = dict(os.environ, CLAUDE_USAGE_DB=self.db.name)
        env.pop("CLAUDE_WRONG_MACHINE_BYPASS", None)
        # Force the Linux platform path regardless of test host hostname:
        # xcrun is Mac-only, and on a non-Mac host detect_platform()→linux.
        if sys.platform == "darwin":
            self.skipTest("test asserts the Linux→Mac-only block path")
        evt = {"tool_name": "Bash", "tool_input": {"command": "xcrun simctl list"},
               "session_id": "s1", "cwd": "/tmp"}
        p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(evt),
                           text=True, capture_output=True, env=env)
        self.assertEqual(p.returncode, 2)  # blocked
        n = sqlite3.connect(self.db.name).execute(
            "SELECT count(*) FROM tool_calls WHERE outcome='deny'").fetchone()[0]
        self.assertEqual(n, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
