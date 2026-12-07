import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "hooks" / "read-bigsource-guard.py"

BIG = "export const x = 1;\n" * 6000  # > 80 KB


def run_hook(file_path, extra_input=None, env=None):
    evt = {"tool_name": "Read", "tool_input": {"file_path": str(file_path)}}
    if extra_input:
        evt["tool_input"].update(extra_input)
    return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(evt),
                          text=True, capture_output=True,
                          env={**os.environ, **(env or {})})


class TestBigSourceGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.big_src = self._mk("apps/mobile/lib/rally/mesh-coordinator.ts", BIG)
        self.small_src = self._mk("apps/mobile/small.ts", "export const y = 1;\n")
        self.big_in_nm = self._mk("node_modules/pkg/index.ts", BIG)
        self.big_dts = self._mk("apps/mobile/types.d.ts", BIG)
        self.big_build = self._mk(".next/server/chunk.js", BIG)
        self.big_md = self._mk("docs/big.md", BIG)

    def _mk(self, rel, content):
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        return p

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _decision(self, p):
        if not p.stdout.strip():
            return None
        return json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"]

    def test_big_first_party_source_denied_with_grep_nudge(self):
        p = run_hook(self.big_src)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self._decision(p), "deny")
        reason = json.loads(p.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("Grep", reason)
        self.assertIn("export const x", reason)  # includes the head

    def test_bounded_read_passes(self):
        self.assertIsNone(self._decision(run_hook(self.big_src, {"limit": 50})))
        self.assertIsNone(self._decision(run_hook(self.big_src, {"offset": 100})))

    def test_node_modules_excluded(self):
        # a big .ts under node_modules is not first-party source
        self.assertIsNone(self._decision(run_hook(self.big_in_nm)))

    def test_dts_excluded(self):
        # declaration files are owned by read-bigdef-guard, not this one
        self.assertIsNone(self._decision(run_hook(self.big_dts)))

    def test_build_dir_excluded(self):
        # build artifacts are owned by read-build-artifact-guard
        self.assertIsNone(self._decision(run_hook(self.big_build)))

    def test_non_source_extension_passes(self):
        self.assertIsNone(self._decision(run_hook(self.big_md)))

    def test_small_source_passes(self):
        self.assertIsNone(self._decision(run_hook(self.small_src)))

    def test_escape_hatch(self):
        self.assertIsNone(self._decision(run_hook(self.big_src, env={"CLAUDE_RAW_BIGSOURCE": "1"})))

    def test_nonexistent_fails_open(self):
        self.assertIsNone(self._decision(run_hook(self.tmp / "apps/mobile/nope.ts")))

    def test_malformed_input_fails_open(self):
        p = subprocess.run([sys.executable, str(HOOK)], input="not json",
                           text=True, capture_output=True)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
