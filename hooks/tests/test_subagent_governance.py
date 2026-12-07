"""Test the SubagentStop observability hook: logs a telemetry row per subagent
completion, fails open on garbage."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1]
SCRIPT = HOOKS / "subagent-governance.py"


class SubagentGovernanceTests(unittest.TestCase):
    def setUp(self):
        self.db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db.close()
        sys.path.insert(0, str(HOOKS))
        os.environ["CLAUDE_USAGE_DB"] = self.db.name
        import importlib
        import usage_log
        importlib.reload(usage_log)
        usage_log.migrate()

    def tearDown(self):
        os.unlink(self.db.name)

    def test_logs_subagent_stop_with_agent_type(self):
        env = dict(os.environ, CLAUDE_USAGE_DB=self.db.name)
        evt = {"hook_event_name": "SubagentStop", "agent_type": "reviewer",
               "session_id": "s1", "cwd": "/tmp"}
        p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(evt),
                           text=True, capture_output=True, env=env)
        self.assertEqual(p.returncode, 0)
        rows = sqlite3.connect(self.db.name).execute(
            "SELECT detail FROM tool_calls WHERE event='SubagentStop'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertIn("reviewer", rows[0][0])

    def test_fails_open_on_garbage(self):
        p = subprocess.run([sys.executable, str(SCRIPT)], input="not json",
                           text=True, capture_output=True)
        self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
