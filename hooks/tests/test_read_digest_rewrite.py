"""read-digest-rewrite: fires only on large unbounded prose/log reads; fail-open
when the model is unavailable; the substitute carries outline + verbatim lines."""
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "read-digest-rewrite.py"


def load():
    loader = importlib.machinery.SourceFileLoader("rdr", str(HOOK))
    spec = importlib.util.spec_from_loader("rdr", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


def run(m, path, extra=None, bounded=False):
    ev = {"hook_event_name": "PreToolUse", "tool_name": "Read",
          "tool_input": {"file_path": path, **({"offset": 1, "limit": 5} if bounded else {})}}
    sys.stdin = io.StringIO(json.dumps(ev))
    out = io.StringIO()
    old = sys.stdout
    sys.stdout = out
    try:
        rc = m.main()
    finally:
        sys.stdout = old
    return rc, out.getvalue()


class T(unittest.TestCase):
    def setUp(self):
        self.m = load()
        self.tmp = tempfile.mkdtemp()
        self.big = os.path.join(self.tmp, "report.md")
        body = "# Title\n\n## Findings\n\nStatus: APPROVED — 0 Blocking\n" + ("filler line\n" * 4000)
        Path(self.big).write_text(body)
        os.environ.pop("CLAUDE_RAW_DIGEST", None)

    def test_small_file_passes_through(self):
        small = os.path.join(self.tmp, "small.md")
        Path(small).write_text("# hi\n")
        rc, out = run(self.m, small)
        self.assertEqual((rc, out), (0, ""))

    def test_bounded_read_passes_through(self):
        rc, out = run(self.m, self.big, bounded=True)
        self.assertEqual(out, "")

    def test_source_file_passes_through(self):
        src = os.path.join(self.tmp, "big.ts")
        Path(src).write_text("x\n" * 30000)
        rc, out = run(self.m, src)
        self.assertEqual(out, "")

    def test_escape_hatch(self):
        os.environ["CLAUDE_RAW_DIGEST"] = "1"
        try:
            rc, out = run(self.m, self.big)
        finally:
            del os.environ["CLAUDE_RAW_DIGEST"]
        self.assertEqual(out, "")

    def test_model_down_is_fail_open(self):
        self.m._summarize = lambda text: (_ for _ in ()).throw(RuntimeError("evo down"))
        rc, out = run(self.m, self.big)
        self.assertEqual((rc, out), (0, ""))

    def test_substitute_has_outline_verdict_and_head(self):
        self.m._summarize = lambda text: "digest of the report"
        rc, out = run(self.m, self.big)
        o = json.loads(out)
        reason = o["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertEqual(o["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("digest of the report", reason)
        self.assertIn("## Findings", reason)          # outline
        self.assertIn("APPROVED", reason)             # verbatim critical line
        self.assertIn("offset/limit", reason)         # the slice instruction
        self.assertLess(len(reason), 6000)


if __name__ == "__main__":
    unittest.main()


class TestHardPass(unittest.TestCase):
    """Audit A9: files >~118 KB pushed num_ctx to 65536 and blew the 75 s
    timeout 48 times (37% of runs). Above HARD_PASS_CHARS the hook passes
    the Read through untouched instead of waiting on a doomed model call."""

    def test_digest_hard_passes_large_file(self):
        m = load()
        called = []
        m._summarize = lambda text: called.append(len(text)) or "SUMMARY"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "review-diff.log"
            p.write_text("error: something\n" * 8000)  # ~136 KB
            rc, out = run(m, str(p))
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertEqual(called, [])

    def test_max_chars_is_under_the_timeout_cliff(self):
        m = load()
        self.assertLessEqual(m.MAX_CHARS, 90_000)
        self.assertEqual(m.HARD_PASS_CHARS, 120_000)
