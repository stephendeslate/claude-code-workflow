#!/usr/bin/env python3
"""RED→GREEN tests for enforce-task-registration.py:
   - deny on cross-session lock held by a LIVE session (+ deny row logged)
   - stale-lock TTL: allow when the owning session is dormant
   - allow when the file isn't claimed
"""
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = HOOKS_DIR / "enforce-task-registration.py"

TASKS_TMPL = """# TASKS
### TASK-001: demo
- **Status:** in-progress
- **Owner:** {owner} — holding the lock
- **Files:** {file}
"""


class TestEnforce(unittest.TestCase):
    def setUp(self):
        self.proj = tempfile.mkdtemp()  # fake cwd
        self.slug = self.proj.replace("/", "-")
        self.projects_root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.projects_root, self.slug))
        self.db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db.close()
        # seed the telemetry schema
        sys.path.insert(0, str(HOOKS_DIR))
        os.environ["CLAUDE_USAGE_DB"] = self.db.name
        import usage_log
        importlib.reload(usage_log)
        usage_log.migrate()
        self.usage_log = usage_log

    def _write_tasks(self, owner, target):
        p = os.path.join(self.projects_root, self.slug, "TASKS.md")
        with open(p, "w") as f:
            f.write(TASKS_TMPL.format(owner=owner, file=target))

    def _run(self, my_session, target):
        env = dict(
            os.environ,
            CLAUDE_USAGE_DB=self.db.name,
            CLAUDE_PROJECTS_DIR=self.projects_root,
            CLAUDE_LOCK_TTL_SECONDS="3600",
        )
        event = {
            "tool_name": "Edit",
            "tool_input": {"file_path": target},
            "cwd": self.proj,
            "session_id": my_session,
        }
        p = subprocess.run(
            [sys.executable, str(SCRIPT)],
            input=json.dumps(event), text=True, capture_output=True, env=env,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        decision = None
        if p.stdout.strip():
            try:
                decision = json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"]
            except Exception:
                decision = None
        return decision, p.stderr

    def _deny_rows(self):
        conn = sqlite3.connect(self.db.name)
        try:
            return conn.execute(
                "SELECT count(*) FROM tool_calls WHERE outcome='deny'"
            ).fetchone()[0]
        finally:
            conn.close()

    def test_deny_when_owner_is_live(self):
        target = "/work/app/payment.ts"
        owner = "live-session-111"
        self._write_tasks(owner, target)
        # owner has very recent telemetry → live
        self.usage_log.log_event("Bash", session_id=owner)
        decision, _ = self._run("my-session-999", target)
        self.assertEqual(decision, "deny")
        self.assertGreaterEqual(self._deny_rows(), 1)  # deny was recorded

    def test_stale_lock_allows(self):
        target = "/work/app/payment.ts"
        owner = "dead-session-222"
        self._write_tasks(owner, target)
        # owner's last telemetry is 10h ago → stale (TTL 1h)
        conn = sqlite3.connect(self.db.name)
        conn.execute(
            "INSERT INTO tool_calls (ts, session_id, tool_name, success, outcome) "
            "VALUES (?, ?, 'Bash', 1, 'success')",
            (int(time.time()) - 36000, owner),
        )
        conn.commit()
        conn.close()
        decision, stderr = self._run("my-session-999", target)
        self.assertIsNone(decision)  # allowed (no deny emitted)
        self.assertIn("dormant", stderr.lower())

    def test_no_telemetry_denies_not_stale(self):
        # Owner has ZERO telemetry rows (brand-new session or DB error). We must
        # NOT treat that as stale — only a real OLD last-seen releases a lock.
        target = "/work/app/payment.ts"
        owner = "ghost-session-no-rows"
        self._write_tasks(owner, target)
        decision, _ = self._run("my-session-999", target)
        self.assertEqual(decision, "deny")

    def test_unclaimed_file_allows(self):
        self._write_tasks("someone", "/work/app/payment.ts")
        decision, _ = self._run("my-session-999", "/work/app/other.ts")
        self.assertIsNone(decision)


if __name__ == "__main__":
    unittest.main(verbosity=2)
