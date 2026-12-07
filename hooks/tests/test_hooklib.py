"""Unit tests for hooklib — the shared hook-payload adapter."""
import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hooklib


class HooklibTests(unittest.TestCase):
    def _ev(self, payload):
        return hooklib.read_event(io.StringIO(json.dumps(payload)))

    def test_read_event_normalizes_fields(self):
        ev = self._ev({"tool_name": "Read",
                       "tool_input": {"file_path": "/a/b.ts", "offset": 5},
                       "cwd": "/proj", "session_id": "abc"})
        self.assertEqual(ev.tool_name, "Read")
        self.assertEqual(ev.file_path, "/a/b.ts")
        self.assertTrue(ev.bounded)
        self.assertEqual(ev.cwd, "/proj")
        self.assertEqual(ev.session_id, "abc")

    def test_missing_fields_are_safe_defaults(self):
        ev = self._ev({"tool_name": "Bash"})
        self.assertEqual(ev.file_path, "")
        self.assertEqual(ev.command, "")
        self.assertFalse(ev.bounded)
        self.assertEqual(ev.cwd, "")

    def test_command_accessor(self):
        ev = self._ev({"tool_name": "Bash", "tool_input": {"command": "eas build"}})
        self.assertEqual(ev.command, "eas build")

    def test_read_event_fails_open_on_garbage(self):
        self.assertIsNone(hooklib.read_event(io.StringIO("not json")))
        self.assertIsNone(hooklib.read_event(io.StringIO("")))

    def test_deny_emits_claude_code_schema(self):
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            hooklib.deny("nope")
        out = json.loads(buf.getvalue())
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertEqual(hso["permissionDecisionReason"], "nope")

    def test_passthrough_is_noop(self):
        self.assertIsNone(hooklib.passthrough())

    def test_tool_response_accessor(self):
        ev = self._ev({"tool_name": "Bash",
                       "tool_response": {"stdout": "ok", "exitCode": 1}})
        self.assertEqual(ev.tool_response, {"stdout": "ok", "exitCode": 1})

    def test_tool_response_missing_is_empty_dict(self):
        ev = self._ev({"tool_name": "Bash"})
        self.assertEqual(ev.tool_response, {})
        # a non-dict tool_response must not blow up downstream .get() calls
        ev2 = self._ev({"tool_name": "Bash", "tool_response": "boom"})
        self.assertEqual(ev2.tool_response, {})

    def test_compact_trigger_accessor(self):
        self.assertEqual(self._ev({"trigger": "auto"}).compact_trigger, "auto")
        self.assertEqual(self._ev({"trigger": "manual"}).compact_trigger, "manual")
        self.assertEqual(self._ev({}).compact_trigger, "")

    def test_add_context_emits_additional_context(self):
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            hooklib.add_context("carry me across", "PostCompact")
        hso = json.loads(buf.getvalue())["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PostCompact")
        self.assertEqual(hso["additionalContext"], "carry me across")

    def test_deny_codex_harness_exits_2_with_stderr(self):
        import contextlib
        import io as _io
        import unittest.mock as mock
        buf = _io.StringIO()
        with mock.patch.object(hooklib, "HARNESS", "codex"):
            with contextlib.redirect_stderr(buf):
                with self.assertRaises(SystemExit) as cm:
                    hooklib.deny("blocked-reason")
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("blocked-reason", buf.getvalue())

    def test_deny_grok_harness_belt_and_braces(self):
        import contextlib
        import io as _io
        import unittest.mock as mock
        out, err = _io.StringIO(), _io.StringIO()
        with mock.patch.object(hooklib, "HARNESS", "grok"):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as cm:
                    hooklib.deny("blocked-reason")
        self.assertEqual(cm.exception.code, 2)                 # exit-2 path
        self.assertIn("blocked-reason", err.getvalue())        # stderr path
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]
                         ["permissionDecision"], "deny")        # JSON path too

    def test_deny_claude_harness_unchanged(self):
        import contextlib
        import io as _io
        import unittest.mock as mock
        buf = _io.StringIO()
        with mock.patch.object(hooklib, "HARNESS", "claude"):
            with contextlib.redirect_stdout(buf):
                hooklib.deny("nope")  # must NOT raise SystemExit on Claude
        self.assertEqual(json.loads(buf.getvalue())["hookSpecificOutput"]
                         ["permissionDecision"], "deny")


if __name__ == "__main__":
    unittest.main()


class TestDenyLogsRow(unittest.TestCase):
    """Audit F (2026-11-02): only wrong-machine/enforce-task logged denies, so
    telemetry showed 20 PreToolUse denies all-time while the read guards fired
    silently. deny(log_detail=...) records a `deny` row, best-effort."""

    def test_deny_logs_row(self):
        import contextlib, os, sqlite3, tempfile
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "usage.db")
            os.environ["CLAUDE_USAGE_DB"] = db
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    hooklib.deny("nope", log_detail="read-bigdef-guard:lucide-react.d.ts",
                                 session_id="s1", cwd="/tmp/x")
                self.assertIn("permissionDecision", buf.getvalue())
                rows = sqlite3.connect(db).execute(
                    "select event, tool_name, outcome, detail, session_id from tool_calls").fetchall()
            finally:
                os.environ.pop("CLAUDE_USAGE_DB", None)
        self.assertEqual(rows, [("PreToolUse", "Read", "deny",
                                 "read-bigdef-guard:lucide-react.d.ts", "s1")])

    def test_deny_without_detail_logs_nothing(self):
        import contextlib, os, tempfile
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "usage.db")
            os.environ["CLAUDE_USAGE_DB"] = db
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    hooklib.deny("nope")
                self.assertFalse(os.path.exists(db))
            finally:
                os.environ.pop("CLAUDE_USAGE_DB", None)


class TestRotateIfOver(unittest.TestCase):
    """Task 28 (audit E): .tasks-push.log (3.4 MB) and anomalies.log (589 KB)
    grew without bound. Size-capped rotation: file → file.1 (one generation)."""

    def test_rotate_if_over(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.log"
            p.write_text("a" * 100)
            self.assertFalse(hooklib.rotate_if_over(p, 1000))
            self.assertTrue(p.exists())
            p.write_text("b" * 2000)
            self.assertTrue(hooklib.rotate_if_over(p, 1000))
            self.assertFalse(p.exists())
            self.assertEqual((Path(d) / "x.log.1").read_text(), "b" * 2000)
            self.assertFalse(hooklib.rotate_if_over(Path(d) / "missing.log", 1000))

    def test_anomaly_alert_rotates_its_log(self):
        import contextlib, importlib.util, io, json, os, tempfile
        from pathlib import Path
        spec = importlib.util.spec_from_file_location("anomaly_alert_rot", str(Path(__file__).resolve().parent.parent / "anomaly-alert.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        with tempfile.TemporaryDirectory() as d:
            m.LOG_PATH = Path(d) / "anomalies.log"
            m.LOG_PATH.write_text("x" * (2 * 1024 * 1024 + 1))
            old = sys.stdin
            sys.stdin = io.StringIO(json.dumps({"tool_name": "Read", "session_id": "s", "cwd": d,
                                                "tool_input": {"file_path": "/x/big.json"},
                                                "tool_response": {"data": "A" * 200_000}}))
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    m.main()
            finally:
                sys.stdin = old
            self.assertTrue((Path(d) / "anomalies.log.1").exists())
            self.assertLess(m.LOG_PATH.stat().st_size, 1000)


class TestDenyOrdering(unittest.TestCase):
    """Review 2026-11-02: the deny envelope must be emitted BEFORE the telemetry
    write, so a slow/locked usage.db can never delay a block."""

    def test_deny_prints_before_logging(self):
        import contextlib, io, sys as _sys
        _sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
        import usage_log
        seen = {}
        orig = usage_log.log_event
        buf = io.StringIO()
        def fake(*a, **k):
            seen["stdout_at_log"] = buf.getvalue()
        usage_log.log_event = fake
        try:
            with contextlib.redirect_stdout(buf):
                hooklib.deny("nope", log_detail="g:x")
        finally:
            usage_log.log_event = orig
        self.assertIn("permissionDecision", seen["stdout_at_log"])
