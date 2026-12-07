"""Audit F (2026-11-02): hooks/telemetry.py carried its own CREATE TABLE +
INSERT next to hooks/usage_log.py (the shared writer used by 14 other files).
Two writers for one table is schema-drift risk; telemetry now delegates."""
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOOKS_DIR))


def _load():
    spec = importlib.util.spec_from_file_location("telemetry_mod", str(HOOKS_DIR / "telemetry.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class TestTelemetryUsesSharedWriter(unittest.TestCase):
    def test_no_schema_in_telemetry(self):
        src = (HOOKS_DIR / "telemetry.py").read_text()
        self.assertNotIn("CREATE TABLE", src)
        self.assertNotIn("INSERT INTO", src)

    def test_telemetry_row_lands_via_usage_log(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "usage.db")
            os.environ["CLAUDE_USAGE_DB"] = db
            try:
                m = _load()
                ev = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "session_id": "t",
                      "cwd": d, "transcript_path": "/tmp/t.jsonl",
                      "tool_input": {"command": "pnpm test"}, "tool_response": {"stdout": "ok"}}
                old = sys.stdin
                sys.stdin = io.StringIO(json.dumps(ev))
                try:
                    self.assertEqual(m.main(), 0)
                finally:
                    sys.stdin = old
                rows = sqlite3.connect(db).execute(
                    "select event, tool_name, outcome, detail, transcript, success from tool_calls").fetchall()
            finally:
                os.environ.pop("CLAUDE_USAGE_DB", None)
        self.assertEqual(rows, [("PostToolUse", "Bash", "success", "verify:unit", "/tmp/t.jsonl", 1)])

    def test_failure_event_is_error_outcome(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "usage.db")
            os.environ["CLAUDE_USAGE_DB"] = db
            try:
                m = _load()
                ev = {"hook_event_name": "PostToolUseFailure", "tool_name": "Bash", "session_id": "t",
                      "cwd": d, "tool_input": {"command": "true"}, "tool_response": {}}
                old = sys.stdin
                sys.stdin = io.StringIO(json.dumps(ev))
                try:
                    m.main()
                finally:
                    sys.stdin = old
                rows = sqlite3.connect(db).execute("select outcome, success from tool_calls").fetchall()
            finally:
                os.environ.pop("CLAUDE_USAGE_DB", None)
        self.assertEqual(rows, [("error", 0)])
