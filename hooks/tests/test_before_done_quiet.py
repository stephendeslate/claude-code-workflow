#!/usr/bin/env python3
"""The Stop gate must not re-run on a tree it already passed, nor race a gate already running.

Owner, 2026-12-04 (client-app): "these stop hooks are really debilitating the flow of the
conversation." Measured that day: every reply, including pure Q&A, re-ran the full 17-command
gate (10+ minutes), because the edit check asks "did this session EVER edit code" and a
days-long session always has. Twice in one day the hook's run collided with a gate the
session had started itself (a shared index.lock, a shared /tmp bundle, a shared test
database), and each collision surfaced as a red gate that blocked the stop.

The gate is NOT weakened:
  - a changed tree (a new commit, a NEW edit to an already-dirty file, a new untracked
    file) runs the gate again;
  - a failure is never cached as a pass;
  - a gate already running is not a pass either: the stop is allowed, and that run's own
    verdict (marker or the session's own command) is the one that counts.
"""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = HOOKS_DIR / "before-done.py"


class TestQuietGate(unittest.TestCase):
    def setUp(self):
        self.proj = tempfile.mkdtemp()
        self.gate_dir = tempfile.mkdtemp()
        self.projects_root = tempfile.mkdtemp()
        self.counter = os.path.join(tempfile.mkdtemp(), "runs")
        self.session = "sess-quiet"
        self._git("init", "-q", ".")
        self._git("config", "user.email", "t@t")
        self._git("config", "user.name", "t")
        Path(self.proj, "a.txt").write_text("one\n")
        self._config({"runOnStop": True, "reviewGate": False,
                      "commands": [f"echo x >> {self.counter}"]})
        self._git("add", "-A"); self._git("commit", "-qm", "base")

    def _config(self, cfg):
        d = os.path.join(self.proj, ".claude"); os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "test-config.json"), "w") as f:
            json.dump(cfg, f)

    def _git(self, *a):
        subprocess.run(["git", *a], cwd=self.proj, capture_output=True)

    def _runs(self) -> int:
        try:
            return len(Path(self.counter).read_text().splitlines())
        except FileNotFoundError:
            return 0

    def _run(self, **extra_env):
        env = dict(os.environ, CLAUDE_PROJECTS_DIR=self.projects_root,
                   CLAUDE_GATE_RESULT_DIR=self.gate_dir,
                   CLAUDE_TASKS_PUSH_ON_STOP="0", **extra_env)
        for k in ("CLAUDE_REVIEW_SKIP", "CLAUDE_PRODUCTION_GATE_SKIP",
                  "CLAUDE_GATE_LOCAL", "CLAUDE_GATE_BACKGROUND_RUN",
                  "CLAUDE_DONE_CHECK_FORCE"):
            if k not in extra_env:
                env.pop(k, None)
        p = subprocess.run([sys.executable, str(SCRIPT)],
                           input=json.dumps({"session_id": self.session, "cwd": self.proj}),
                           text=True, capture_output=True, env=env, cwd=self.proj)
        return p, (p.stdout or "") + (p.stderr or "")

    # ---- pass cache ----

    def test_an_unchanged_tree_that_passed_is_not_gated_again(self):
        self._run()
        self.assertEqual(self._runs(), 1)
        p, out = self._run()
        self.assertEqual(p.returncode, 0, out)
        self.assertEqual(self._runs(), 1, "re-ran the gate on a tree it already passed")
        self.assertIn("already passed", out)

    def test_a_new_commit_is_gated(self):
        self._run()
        Path(self.proj, "a.txt").write_text("two\n")
        self._git("commit", "-qam", "change")
        self._run()
        self.assertEqual(self._runs(), 2)

    def test_a_second_edit_to_an_already_dirty_file_is_gated(self):
        """`git status --porcelain` reads ` M a.txt` both times: the shape alone is not enough."""
        Path(self.proj, "a.txt").write_text("dirty once\n")
        self._run()
        Path(self.proj, "a.txt").write_text("dirty twice\n")
        self._run()
        self.assertEqual(self._runs(), 2)

    def test_a_new_untracked_file_is_gated(self):
        self._run()
        Path(self.proj, "new.ts").write_text("x\n")
        self._run()
        self.assertEqual(self._runs(), 2)

    def test_a_failure_is_never_cached_as_a_pass(self):
        self._config({"runOnStop": True, "reviewGate": False,
                      "commands": [f"echo x >> {self.counter}; false"]})
        self._git("commit", "-qam", "failing gate")
        p1, _ = self._run()
        p2, _ = self._run()
        self.assertEqual(self._runs(), 2, "a red tree must be gated (and blocked) every time")
        self.assertIn('"decision"', p2.stdout)

    def test_force_still_runs(self):
        self._run()
        self._run(CLAUDE_DONE_CHECK_FORCE="1")
        self.assertEqual(self._runs(), 2)

    # ---- a gate already running ----

    def test_does_not_race_a_runner_already_running_in_this_project(self):
        script = Path(self.proj, "fake-gate.sh")
        script.write_text(f"echo x >> {self.counter}\nsleep 20\n")
        self._config({"runOnStop": True, "reviewGate": False,
                      "commands": ["true"], "runner": "bash fake-gate.sh"})
        self._git("add", "-A"); self._git("commit", "-qm", "runner")
        other = subprocess.Popen(["bash", "fake-gate.sh"], cwd=self.proj)
        try:
            time.sleep(0.5)
            p, out = self._run()
            self.assertEqual(p.returncode, 0, out)
            self.assertEqual(self._runs(), 1, "started a second gate beside the running one")
            self.assertIn("already running", out)
            self.assertNotIn('"decision"', p.stdout)
        finally:
            other.kill(); other.wait()

    def test_a_runner_in_another_project_does_not_count(self):
        elsewhere = tempfile.mkdtemp()
        Path(elsewhere, "fake-gate.sh").write_text("sleep 20\n")
        Path(self.proj, "fake-gate.sh").write_text(f"echo x >> {self.counter}\n")
        self._config({"runOnStop": True, "reviewGate": False,
                      "commands": ["true"], "runner": "bash fake-gate.sh"})
        self._git("add", "-A"); self._git("commit", "-qm", "runner")
        other = subprocess.Popen(["bash", "fake-gate.sh"], cwd=elsewhere)
        try:
            time.sleep(0.3)
            self._run()
            self.assertEqual(self._runs(), 1)
        finally:
            other.kill(); other.wait()


if __name__ == "__main__":
    unittest.main()
