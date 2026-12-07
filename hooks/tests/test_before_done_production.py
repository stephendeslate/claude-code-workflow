#!/usr/bin/env python3
"""Tests for before-done.py tiered PRODUCTION gate (gates.fast / gates.production).

Black-box via subprocess (mirrors test_before_done_review.py). Gate commands are
plain shell (`true`/`false`/`exit 127`) so no pnpm is needed.
"""
import json, os, sqlite3, subprocess, sys, tempfile, unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = HOOKS_DIR / "before-done.py"


def _tool_use(name, **inp):
    return {"type": "assistant",
            "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}}


class _Base(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(HOOKS_DIR))
        self.proj = tempfile.mkdtemp()
        self.slug = "-" + self.proj.lstrip("/").replace("/", "-")
        self.projects_root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.projects_root, self.slug))
        self.session = "sess-x"
        self.jsonl = os.path.join(self.projects_root, self.slug, f"{self.session}.jsonl")
        self.db = tempfile.NamedTemporaryFile(suffix=".db", delete=False); self.db.close()
        os.environ["CLAUDE_USAGE_DB"] = self.db.name
        import importlib, usage_log
        importlib.reload(usage_log); usage_log.migrate()

    def tearDown(self):
        try: os.unlink(self.db.name)
        except OSError: pass
        os.environ.pop("CLAUDE_USAGE_DB", None)

    def _session(self, lines):
        with open(self.jsonl, "w") as f:
            for o in lines: f.write(json.dumps(o) + "\n")

    def _config(self, **kw):
        d = os.path.join(self.proj, ".claude"); os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "test-config.json"), "w") as f: json.dump(kw, f)

    def _write(self, rel, content):
        p = os.path.join(self.proj, rel); os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f: f.write(content)
        return p

    def _run(self, **env_extra):
        env = dict(os.environ, CLAUDE_PROJECTS_DIR=self.projects_root, CLAUDE_USAGE_DB=self.db.name)
        for k in ("CLAUDE_REVIEW_SKIP", "CLAUDE_PRODUCTION_GATE_SKIP"): env.pop(k, None)
        env.update(env_extra)
        evt = {"session_id": self.session, "cwd": self.proj}
        return subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(evt),
                              text=True, capture_output=True, env=env)

    def _rows(self, like):
        return sqlite3.connect(self.db.name).execute(
            "SELECT count(*) FROM tool_calls WHERE detail LIKE ?", (like,)).fetchone()[0]

    def _edit(self, rel):
        return [_tool_use("Edit", file_path=f"{self.proj}/{rel}"),
                _tool_use("Agent", subagent_type="reviewer")]


class TestProductionTier(_Base):
    def test_block_fires_on_critical_edit(self):
        self._config(runOnStop=True,
                     gates={"fast": [], "production": [
                         {"name": "e2e", "command": "false", "enforcement": "block"}]})
        self._session(self._edit("src/lib/payment.ts"))
        p = self._run()
        self.assertEqual(p.returncode, 2)
        self.assertIn("payment", p.stderr.lower() + p.stdout.lower())

    def test_skipped_when_no_critical_edit(self):
        self._config(runOnStop=True,
                     gates={"fast": [], "production": [
                         {"name": "e2e", "command": "false", "enforcement": "block"}]})
        self._session(self._edit("src/components/button.tsx"))
        p = self._run()
        self.assertEqual(p.returncode, 0)

    def test_warn_does_not_block(self):
        self._config(runOnStop=True,
                     gates={"fast": [], "production": [
                         {"name": "deps", "command": "false", "enforcement": "warn", "trigger": "always"}]})
        self._session(self._edit("src/components/button.tsx"))
        p = self._run()
        self.assertEqual(p.returncode, 0)
        self.assertIn("deps", p.stderr.lower())

    def test_legacy_commands_still_block(self):
        self._config(runOnStop=True, commands=["false"])
        self._session(self._edit("src/components/button.tsx"))
        p = self._run()
        self.assertEqual(p.returncode, 2)

    def test_undeterminable_transcript_warns_not_silent_skip(self):
        # No transcript written -> critical-path detection is undeterminable.
        # A production BLOCK command must surface as a WARN (exit 0, logged),
        # never be silently skipped.
        self._config(runOnStop=True,
                     gates={"production": [
                         {"name": "rls", "command": "false", "enforcement": "block"}]})
        p = self._run(CLAUDE_DONE_CHECK_FORCE="1")  # force past the edit-check
        self.assertEqual(p.returncode, 0)               # not wedged
        self.assertIn("rls", p.stderr.lower())          # surfaced, not silent
        self.assertGreaterEqual(self._rows("production-skip-undeterminable%"), 1)

    def test_needsenv_sources_envfile(self):
        self._write(".env.local", "SECRET=present\n")
        self._config(runOnStop=True, envFile=".env.local",
                     gates={"production": [
                         {"name": "rls", "command": 'test -n "$SECRET"',
                          "enforcement": "block", "needsEnv": True, "trigger": "always"}]})
        self._session(self._edit("src/components/button.tsx"))
        p = self._run()
        self.assertEqual(p.returncode, 0)  # env sourced -> SECRET set -> pass

    def test_needsenv_missing_file_warns_not_blocks(self):
        self._config(runOnStop=True, envFile=".env.local",
                     gates={"production": [
                         {"name": "rls", "command": 'test -n "$SECRET"',
                          "enforcement": "block", "needsEnv": True, "trigger": "always"}]})
        self._session(self._edit("src/components/button.tsx"))  # no .env.local written
        p = self._run()
        self.assertEqual(p.returncode, 0)         # unrunnable -> WARN, never false block-pass
        self.assertIn("envfile missing", p.stderr.lower())

    def test_exit_127_warns_not_blocks(self):
        self._config(runOnStop=True,
                     gates={"production": [
                         {"name": "e2e", "command": "exit 127",
                          "enforcement": "block", "trigger": "always"}]})
        self._session(self._edit("src/components/button.tsx"))
        p = self._run()
        self.assertEqual(p.returncode, 0)          # not-found -> WARN
        self.assertIn("e2e", p.stderr.lower())

    def test_production_skip_env_allows_and_logs(self):
        self._config(runOnStop=True,
                     gates={"production": [
                         {"name": "e2e", "command": "false",
                          "enforcement": "block", "trigger": "always"}]})
        self._session(self._edit("src/lib/payment.ts"))
        p = self._run(CLAUDE_PRODUCTION_GATE_SKIP="1")
        self.assertEqual(p.returncode, 0)          # production tier skipped
        self.assertGreaterEqual(self._rows("production-gate-override%"), 1)


class TestWorktreeEnvFallback(_Base):
    """A linked git worktree has no `.env.local` of its own, because the file is gitignored
    and lives in the checkout somebody actually pulled it into. The credential is a property
    of the MACHINE, not of the checkout — so a worktree inherited an `unrunnable` WARN and the
    gate silently never ran there.

    Measured on pocketplur 2026-08-20: 658 `production-warn` rows since the tier was added,
    410 of them from worktrees, ZERO runs. The gate cannot be satisfied by remembering to copy
    a file into every worktree; it has to resolve the primary checkout itself."""

    def _repo_with_worktree(self):
        """Return (primary, worktree) as a real git repo + linked worktree."""
        primary = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", primary], check=True)
        for k, v in (("user.email", "t@t"), ("user.name", "t")):
            subprocess.run(["git", "-C", primary, "config", k, v], check=True)
        open(os.path.join(primary, "seed"), "w").write("x")
        subprocess.run(["git", "-C", primary, "add", "-A"], check=True)
        subprocess.run(["git", "-C", primary, "commit", "-qm", "seed"], check=True)
        wt = tempfile.mkdtemp() + "-wt"
        subprocess.run(["git", "-C", primary, "worktree", "add", "-q", wt, "-b", "wtbr"], check=True)
        return primary, wt

    def _point_at(self, root):
        """Re-aim the harness at `root` as the project (slug + transcript follow the path)."""
        self.proj = root
        self.slug = "-" + root.lstrip("/").replace("/", "-")
        os.makedirs(os.path.join(self.projects_root, self.slug), exist_ok=True)
        self.jsonl = os.path.join(self.projects_root, self.slug, f"{self.session}.jsonl")

    def _gate(self):
        self._config(runOnStop=True, envFile=".env.local",
                     gates={"production": [
                         {"name": "rls", "command": 'test -n "$SECRET"',
                          "enforcement": "block", "needsEnv": True, "trigger": "always"}]})
        self._session(self._edit("src/components/button.tsx"))

    def test_worktree_inherits_the_primary_checkouts_envfile(self):
        """THE test. The worktree has no env file; the primary does; the gate must RUN."""
        primary, wt = self._repo_with_worktree()
        open(os.path.join(primary, ".env.local"), "w").write("SECRET=from-primary\n")
        self._point_at(wt)
        self._gate()
        p = self._run()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("envfile missing", p.stderr.lower(),
                         "the worktree still reported unrunnable — the fallback did not fire")
        self.assertIn("primary checkout", p.stderr.lower(),
                      "the fallback fired SILENTLY; borrowing another checkout's credentials "
                      "must always say so")

    def test_the_worktrees_own_envfile_wins_over_the_primarys(self):
        """Positive control on precedence: the fallback may only fill a GAP."""
        primary, wt = self._repo_with_worktree()
        open(os.path.join(primary, ".env.local"), "w").write("SECRET=\n")   # would FAIL the gate
        open(os.path.join(wt, ".env.local"), "w").write("SECRET=own\n")     # passes
        self._point_at(wt)
        self._gate()
        p = self._run()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("primary checkout", p.stderr.lower(),
                         "the primary was consulted even though the worktree had its own file")

    def test_worktree_still_warns_when_the_primary_lacks_it_too(self):
        """No file anywhere is still unrunnable — a WARN, never a silent block-pass."""
        primary, wt = self._repo_with_worktree()
        self._point_at(wt)
        self._gate()
        p = self._run()
        self.assertEqual(p.returncode, 0)
        self.assertIn("envfile missing", p.stderr.lower())

    def test_a_plain_directory_gets_no_fallback(self):
        """Not a git worktree at all -> unchanged behaviour. The fallback must not widen
        into 'go hunting for an env file somewhere on this machine'."""
        self._gate()                      # self.proj is a bare mkdtemp, no git
        p = self._run()
        self.assertEqual(p.returncode, 0)
        self.assertIn("envfile missing", p.stderr.lower())

    def test_the_primary_of_a_NON_worktree_repo_is_not_consulted(self):
        """A normal clone IS its own primary; resolving it must be a no-op, not a
        self-referential 'found it' that masks a missing file."""
        primary = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", primary], check=True)
        self._point_at(primary)
        self._gate()
        p = self._run()
        self.assertEqual(p.returncode, 0)
        self.assertIn("envfile missing", p.stderr.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
