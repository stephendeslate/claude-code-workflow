#!/usr/bin/env python3
"""The BACKGROUND gate must not block on a verdict that predates the fix.

`backgroundOnStop` makes the gate TRAILING: the run detaches, a failure lands in
a durable marker, and the NEXT stop blocks on it. The marker recorded *what*
failed but not *what it ran against*, so a failure stayed authoritative forever
— including after the fix landed. Measured 2026-09-07 on pocketplur: five
consecutive stops blocked on verdicts that were already green (a stale
`.next/types`, a ledger from a branch 352 commits behind, ICM stamps merged
hours earlier). Each cost a diagnosis to conclude "already fixed", which is the
cry-wolf that teaches people to reach for the override.

The gate is NOT weakened: an unchanged tree still blocks, and a marker from
before fingerprints existed still blocks.
"""
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = HOOKS_DIR / "before-done.py"
BLOCK_TEXT = "the previous BACKGROUND gate run FAILED"


class TestStaleVerdict(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(HOOKS_DIR))
        self.proj = tempfile.mkdtemp()
        self.gate_dir = tempfile.mkdtemp()
        self.projects_root = tempfile.mkdtemp()
        self.session = "sess-stale"
        os.makedirs(os.path.join(self.projects_root,
                                 "-" + self.proj.lstrip("/").replace("/", "-")))
        self._git("init", "-q", ".")
        self._git("config", "user.email", "t@t")
        self._git("config", "user.name", "t")
        d = os.path.join(self.proj, ".claude"); os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "test-config.json"), "w") as f:
            json.dump({"runOnStop": True, "backgroundOnStop": True,
                       "gates": {"fast": [{"name": "noop", "command": "true",
                                           "enforcement": "block"}]}}, f)
        self._git("add", "-A"); self._git("commit", "-qm", "base")

    def _git(self, *a):
        subprocess.run(["git", *a], cwd=self.proj, capture_output=True)

    def _mod(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("_bd", SCRIPT)
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def _marker(self, payload):
        m = self._mod()
        p = Path(self.gate_dir) / (m._slug(Path(self.proj)) + ".json")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload))
        return p

    def _fail(self, **extra):
        base = {"status": "fail", "command": "pnpm check:whatever", "tier": "fast",
                "detail": "the failure text", "finished_at": "2026-09-06T00:00:00",
                "project": self.proj}
        base.update(extra)
        return base

    def _run(self):
        env = dict(os.environ, CLAUDE_PROJECTS_DIR=self.projects_root,
                   CLAUDE_GATE_RESULT_DIR=self.gate_dir,
                   CLAUDE_TASKS_PUSH_ON_STOP="0")
        for k in ("CLAUDE_REVIEW_SKIP", "CLAUDE_PRODUCTION_GATE_SKIP"): env.pop(k, None)
        p = subprocess.run([sys.executable, str(SCRIPT)],
                           input=json.dumps({"session_id": self.session, "cwd": self.proj}),
                           text=True, capture_output=True, env=env, cwd=self.proj)
        return p, (p.stdout or "") + (p.stderr or "")

    def test_blocks_when_tree_is_unchanged(self):
        """The verdict still describes this exact tree — it stands."""
        fp = self._mod()._tree_fingerprint(Path(self.proj))
        self._marker(self._fail(fingerprint=fp))
        _, out = self._run()
        self.assertIn(BLOCK_TEXT, out)
        self.assertIn("UNCHANGED since that run", out)

    def test_does_not_block_after_a_commit(self):
        """The fix landing is the single likeliest change between run and stop."""
        self._marker(self._fail(fingerprint=self._mod()._tree_fingerprint(Path(self.proj))))
        Path(self.proj, "fix.txt").write_text("the fix")
        self._git("add", "-A"); self._git("commit", "-qm", "the fix")
        _, out = self._run()
        self.assertNotIn(BLOCK_TEXT, out)
        self.assertIn("tree has changed since", out)

    def test_does_not_block_after_an_uncommitted_edit(self):
        """A dirty tree counts too — the fix need not be committed yet."""
        self._marker(self._fail(fingerprint=self._mod()._tree_fingerprint(Path(self.proj))))
        Path(self.proj, "dirty.txt").write_text("edited, not staged")
        _, out = self._run()
        self.assertNotIn(BLOCK_TEXT, out)

    def test_legacy_marker_without_a_fingerprint_still_blocks(self):
        """Back-compat: a marker written before this field existed is not a licence."""
        self._marker(self._fail())          # no fingerprint key at all
        _, out = self._run()
        self.assertIn(BLOCK_TEXT, out)

    def test_non_git_project_still_blocks(self):
        """No fingerprint obtainable → keep the old behaviour, never go quiet."""
        import shutil
        shutil.rmtree(os.path.join(self.proj, ".git"))
        self._marker(self._fail(fingerprint="whatever"))
        _, out = self._run()
        self.assertIn(BLOCK_TEXT, out)


if __name__ == "__main__":
    unittest.main()
