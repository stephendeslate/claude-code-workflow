#!/usr/bin/env python3
"""before-done.py `runner`: execute the RESOLVED gate list somewhere else.

A project whose gate is too heavy for the machine the session runs on (client-app
on the Mac, 2026-09-12) names a `runner` command. The hook still resolves
`commands` / `gates` — tiers, triggers, enforcement — but instead of running N
local commands it runs the runner ONCE and hands it the resolved list in
`CLAUDE_GATE_COMMANDS`, one per line. The list stays in `commands` because
`production-grade-report`, `pg-static-check` and `/done-check` read it; pocketplur
tried pointing the list itself at a wrapper and had to revert (a release script
read the key). `CLAUDE_GATE_LOCAL=1` runs the list here as before.

Black-box via subprocess, same harness as test_before_done_production.py.
"""
import json, os, sqlite3, subprocess, sys, tempfile, unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = HOOKS_DIR / "before-done.py"


def _tool_use(name, **inp):
    return {"type": "assistant",
            "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}}


class TestRunner(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(HOOKS_DIR))
        self.proj = tempfile.mkdtemp()
        self.slug = "-" + self.proj.lstrip("/").replace("/", "-")
        self.projects_root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.projects_root, self.slug))
        self.session = "sess-runner"
        self.jsonl = os.path.join(self.projects_root, self.slug, f"{self.session}.jsonl")
        self.db = tempfile.NamedTemporaryFile(suffix=".db", delete=False); self.db.close()
        os.environ["CLAUDE_USAGE_DB"] = self.db.name
        import importlib, usage_log
        importlib.reload(usage_log); usage_log.migrate()
        # The runner records what it was handed, then exits as told.
        self.seen = os.path.join(self.proj, "seen.txt")
        self.runner = os.path.join(self.proj, "runner.sh")
        with open(self.runner, "w") as f:
            f.write("#!/bin/sh\nprintf '%s' \"$CLAUDE_GATE_COMMANDS\" > \"$1\"\nexit \"$2\"\n")
        os.chmod(self.runner, 0o755)
        with open(self.jsonl, "w") as f:
            f.write(json.dumps(_tool_use("Edit", file_path=f"{self.proj}/src/a.ts")) + "\n")

    def tearDown(self):
        try: os.unlink(self.db.name)
        except OSError: pass
        os.environ.pop("CLAUDE_USAGE_DB", None)

    def _config(self, **kw):
        d = os.path.join(self.proj, ".claude"); os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "test-config.json"), "w") as f: json.dump(kw, f)

    def _runner(self, rc):
        return f"sh {self.runner} {self.seen} {rc}"

    def _run(self, **env_extra):
        env = dict(os.environ, CLAUDE_PROJECTS_DIR=self.projects_root, CLAUDE_USAGE_DB=self.db.name)
        for k in ("CLAUDE_REVIEW_SKIP", "CLAUDE_PRODUCTION_GATE_SKIP", "CLAUDE_GATE_LOCAL"):
            env.pop(k, None)
        env.update(env_extra)
        evt = {"session_id": self.session, "cwd": self.proj}
        return subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(evt),
                              text=True, capture_output=True, env=env)

    def _seen(self):
        with open(self.seen) as f: return f.read()

    def test_runner_runs_instead_of_the_local_list(self):
        # `false` would block if run here. A green runner must pass the stop.
        self._config(runOnStop=True, commands=["false", "true"], runner=self._runner(0))
        p = self._run()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self._seen(), "false\ntrue")

    def test_runner_failure_blocks_the_stop(self):
        self._config(runOnStop=True, commands=["true"], runner=self._runner(1))
        p = self._run()
        self.assertEqual(p.returncode, 2)
        self.assertIn("runner.sh", p.stderr)

    def test_local_env_bypasses_the_runner(self):
        # CLAUDE_GATE_LOCAL=1: the list runs here; a red runner is never consulted.
        self._config(runOnStop=True, commands=["true"], runner=self._runner(1))
        p = self._run(CLAUDE_GATE_LOCAL="1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(os.path.exists(self.seen))

    def test_runner_receives_the_RESOLVED_list_not_the_raw_config(self):
        # No critical edit → the production command is not triggered, so the
        # runner must not receive it. Triggers are the hook's job, not the runner's.
        self._config(runOnStop=True, runner=self._runner(0),
                     gates={"fast": ["true"],
                            "production": [{"command": "e2e-prod", "enforcement": "block"}]})
        p = self._run()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self._seen(), "true")


if __name__ == "__main__":
    unittest.main()
