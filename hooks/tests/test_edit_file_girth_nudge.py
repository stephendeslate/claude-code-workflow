import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "hooks" / "edit-file-girth-nudge.py"


def run_hook(file_path, session="sess-A", event="PostToolUse", env=None):
    evt = {"tool_name": "Edit", "hook_event_name": event,
           "session_id": session, "tool_input": {"file_path": str(file_path)}}
    return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(evt),
                          text=True, capture_output=True,
                          env={**os.environ, **(env or {})})


class TestEditGirthNudge(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.state = self.tmp / "state"
        self.big = self._mk("big.ts", "const a = 1;\n" * 1600)   # > 1500 lines
        self.small = self._mk("small.ts", "const a = 1;\n" * 400)
        self.big_md = self._mk("notes.md", "line\n" * 1600)      # not source

    def _mk(self, name, content):
        p = self.tmp / name
        p.write_text(content)
        return p

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _env(self):
        return {"CLAUDE_EDIT_GIRTH_STATE": str(self.state)}

    def _added_context(self, p):
        """The additionalContext text the hook injected, or '' if none."""
        out = p.stdout.strip()
        if not out:
            return ""
        try:
            return json.loads(out)["hookSpecificOutput"]["additionalContext"]
        except Exception:
            return ""

    def test_never_blocks(self):
        # Non-blocking: exit 0 and no permissionDecision (only additionalContext).
        p = run_hook(self.big, env=self._env())
        self.assertEqual(p.returncode, 0)
        self.assertNotIn("permissionDecision", p.stdout)

    def test_big_source_file_nudges_the_model(self):
        # The nudge must reach the MODEL via additionalContext, not user-only stderr.
        p = run_hook(self.big, env=self._env())
        self.assertIn("splitting", self._added_context(p).lower())

    def test_debounced_per_session_and_file(self):
        run_hook(self.big, env=self._env())                     # first: nudges
        p2 = run_hook(self.big, env=self._env())                # second: silent
        self.assertEqual(self._added_context(p2), "")

    def test_small_file_silent(self):
        self.assertEqual(self._added_context(run_hook(self.small, env=self._env())), "")

    def test_non_source_silent(self):
        self.assertEqual(self._added_context(run_hook(self.big_md, env=self._env())), "")

    def test_escape_hatch_off(self):
        env = dict(self._env(), CLAUDE_EDIT_SPLIT_OFF="1")
        self.assertEqual(self._added_context(run_hook(self.big, env=env)), "")

    def test_threshold_override(self):
        env = dict(self._env(), CLAUDE_EDIT_SPLIT_LINES="100")
        self.assertIn("splitting", self._added_context(run_hook(self.small, env=env)).lower())

    def test_malformed_input_fails_open(self):
        p = subprocess.run([sys.executable, str(HOOK)], input="not json",
                           text=True, capture_output=True)
        self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
