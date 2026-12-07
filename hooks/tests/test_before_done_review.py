#!/usr/bin/env python3
"""Tests for before-done.py critical-path REVIEW logic.

Two behaviors:
  - WARN (non-blocking) when the project is NOT gated (no runOnStop).
  - BLOCK (exit 2) when the project IS gated (runOnStop) and critical-path
    files were edited with no REAL reviewer — satisfied by a reviewer agent or
    /code-review|/security-review, NOT a local screen (panel-review). CLAUDE_REVIEW_SKIP=1 overrides
    (allowed, but logged). Both block + override write a telemetry row.
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = HOOKS_DIR / "before-done.py"


def _tool_use(name, **inp):
    return {"type": "assistant",
            "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}}


class _Base(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(HOOKS_DIR))
        self.proj = tempfile.mkdtemp()                 # real cwd
        self.slug = "-" + self.proj.lstrip("/").replace("/", "-")
        self.projects_root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.projects_root, self.slug))
        self.session = "sess-x"
        self.jsonl = os.path.join(self.projects_root, self.slug, f"{self.session}.jsonl")
        self.db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db.close()
        os.environ["CLAUDE_USAGE_DB"] = self.db.name
        import importlib, usage_log
        importlib.reload(usage_log)
        usage_log.migrate()

    def tearDown(self):
        try:
            os.unlink(self.db.name)
        except OSError:
            pass
        os.environ.pop("CLAUDE_USAGE_DB", None)

    def _session(self, lines):
        with open(self.jsonl, "w") as f:
            for o in lines:
                f.write(json.dumps(o) + "\n")

    def _config(self, **kw):
        d = os.path.join(self.proj, ".claude")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "test-config.json"), "w") as f:
            json.dump(kw, f)

    def _run(self, **env_extra):
        env = dict(os.environ, CLAUDE_PROJECTS_DIR=self.projects_root,
                   CLAUDE_USAGE_DB=self.db.name)
        env.pop("CLAUDE_REVIEW_SKIP", None)
        env.update(env_extra)
        evt = {"session_id": self.session, "cwd": self.proj}
        return subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(evt),
                              text=True, capture_output=True, env=env)

    def _rows(self, like):
        return sqlite3.connect(self.db.name).execute(
            "SELECT count(*) FROM tool_calls WHERE outcome='deny' AND detail LIKE ?",
            (like,)).fetchone()[0]


class TestWarnPath(_Base):
    """No runOnStop → non-blocking warn only."""

    def test_warns_on_critical_edit_no_config(self):
        self._session([_tool_use("Edit", file_path=f"{self.proj}/src/lib/payment.ts")])
        p = self._run()
        self.assertEqual(p.returncode, 0)          # never blocks when not gated
        self.assertIn("review", p.stderr.lower())

    def test_warns_even_when_only_panel_review_ran(self):
        # panel-review no longer SATISFIES review → warn still fires (no config = warn path).
        self._session([
            _tool_use("Edit", file_path=f"{self.proj}/src/app/api/webhooks/x/route.ts"),
            _tool_use("Bash", command="git diff main...HEAD | panel-review"),
        ])
        p = self._run()
        self.assertEqual(p.returncode, 0)
        self.assertIn("review", p.stderr.lower())

    def test_no_warn_when_real_reviewer_ran(self):
        self._session([
            _tool_use("Edit", file_path=f"{self.proj}/src/db/migrations/0003.sql"),
            _tool_use("Agent", subagent_type="nextjs-supabase-reviewer"),
        ])
        p = self._run()
        self.assertEqual(p.returncode, 0)
        self.assertNotIn("critical-path", p.stderr.lower())


class TestBlockGate(_Base):
    """runOnStop true → hard block on critical + unreviewed."""

    def test_blocks_critical_unreviewed(self):
        self._config(runOnStop=True, commands=[])
        self._session([_tool_use("Edit", file_path=f"{self.proj}/src/lib/payment.ts")])
        p = self._run()
        self.assertEqual(p.returncode, 2)           # BLOCKED
        self.assertIn("review", p.stderr.lower())
        self.assertGreaterEqual(self._rows("review-block%"), 1)

    def test_allows_when_real_reviewer_ran(self):
        self._config(runOnStop=True, commands=[])
        self._session([
            _tool_use("Edit", file_path=f"{self.proj}/src/lib/auth.ts"),
            _tool_use("Skill", skill="code-review"),
        ])
        p = self._run()
        self.assertEqual(p.returncode, 0)

    def test_override_allows_and_logs(self):
        self._config(runOnStop=True, commands=[])
        self._session([_tool_use("Edit", file_path=f"{self.proj}/src/lib/payment.ts")])
        p = self._run(CLAUDE_REVIEW_SKIP="1")
        self.assertEqual(p.returncode, 0)           # override lets it through
        self.assertGreaterEqual(self._rows("review-override%"), 1)

    def test_panel_review_only_still_blocks(self):
        self._config(runOnStop=True, commands=[])
        self._session([
            _tool_use("Edit", file_path=f"{self.proj}/src/lib/payment.ts"),
            _tool_use("Bash", command="git diff | panel-review"),
        ])
        p = self._run()
        self.assertEqual(p.returncode, 2)           # panel-review does NOT satisfy

    def test_test_file_only_does_not_block(self):
        self._config(runOnStop=True, commands=[])
        self._session([_tool_use("Edit", file_path=f"{self.proj}/src/lib/payment.test.ts")])
        p = self._run()
        self.assertEqual(p.returncode, 0)           # pure test file → not critical

    def test_reviewgate_false_warns_not_blocks(self):
        self._config(runOnStop=True, commands=[], reviewGate=False)
        self._session([_tool_use("Edit", file_path=f"{self.proj}/src/lib/payment.ts")])
        p = self._run()
        self.assertEqual(p.returncode, 0)           # opted out of the block
        self.assertIn("review", p.stderr.lower())   # still warns


if __name__ == "__main__":
    unittest.main(verbosity=2)
