import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "hooks" / "read-bigdef-guard.py"


def run_hook(file_path, extra_input=None, env=None):
    evt = {"tool_name": "Read", "tool_input": {"file_path": str(file_path)}}
    if extra_input:
        evt["tool_input"].update(extra_input)
    p = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(evt),
                       text=True, capture_output=True,
                       env={**os.environ, **(env or {})})
    return p


class TestBigDefGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        # a big .d.ts under a node_modules path
        self.big = self.tmp / "node_modules" / "lucide" / "x.d.ts"
        self.big.parent.mkdir(parents=True)
        self.big.write_text("export const X: string;\n" * 6000)  # > 80KB
        self.small = self.tmp / "node_modules" / "lucide" / "small.d.ts"
        self.small.write_text("export const Y: string;\n")
        self.src = self.tmp / "src" / "big.d.ts"  # project source, not node_modules
        self.src.parent.mkdir(parents=True)
        self.src.write_text("export const Z: string;\n" * 6000)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _decision(self, p):
        if not p.stdout.strip():
            return None
        return json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"]

    def test_big_dep_dts_is_denied_with_nudge(self):
        p = run_hook(self.big)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self._decision(p), "deny")
        reason = json.loads(p.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("Grep", reason)
        self.assertIn("export const X", reason)  # includes the head

    def test_small_dep_dts_passes(self):
        self.assertIsNone(self._decision(run_hook(self.small)))

    def test_project_source_dts_passes(self):
        # big, but NOT under node_modules → never guarded
        self.assertIsNone(self._decision(run_hook(self.src)))

    def test_bounded_read_passes(self):
        # explicit offset/limit = the agent is already being surgical
        self.assertIsNone(self._decision(run_hook(self.big, {"limit": 50})))

    def test_escape_hatch(self):
        self.assertIsNone(self._decision(run_hook(self.big, env={"CLAUDE_RAW_BIGDEF": "1"})))

    def test_nonexistent_file_fails_open(self):
        self.assertIsNone(self._decision(run_hook(self.tmp / "node_modules" / "nope.d.ts")))

    def test_malformed_input_fails_open(self):
        p = subprocess.run([sys.executable, str(HOOK)], input="not json",
                           text=True, capture_output=True)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
