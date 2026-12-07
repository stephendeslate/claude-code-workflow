import json, os, subprocess, sys, tempfile, textwrap, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "hooks" / "asc-build-health-trigger.py"

FAKE_HEALTH = {"app": "6768796421", "build": "258", "processingState": "VALID",
               "installCount": 2, "crashCount": 1, "feedbackCount": 0, "sessionCount": 3}


class TestAscHealthTrigger(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.state = self.tmp / "state"
        self.stub = self.tmp / "asc-build-health"
        self.stub.write_text(textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import json
            print(json.dumps({FAKE_HEALTH!r}))
        """))
        self.stub.chmod(0o755)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, command, session="s1", env=None):
        evt = {"tool_name": "Bash", "hook_event_name": "PostToolUse", "session_id": session,
               "cwd": str(self.tmp), "tool_input": {"command": command}}
        e = {**os.environ, "ASC_HEALTH_BIN": str(self.stub),
             "ASC_HEALTH_STATE": str(self.state), **(env or {})}
        return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(evt),
                              text=True, capture_output=True, env=e)

    def test_build_command_surfaces_health_via_rewake(self):
        p = self._run("eas build --platform ios --profile production")
        self.assertEqual(p.returncode, 2)                 # asyncRewake wake signal
        self.assertIn("crashes=1", p.stderr)
        self.assertIn("build 258", p.stderr)
        # durable backstop written
        self.assertTrue((self.state / "6768796421.md").exists())

    def test_submit_command_also_triggers(self):
        p = self._run("eas submit --platform ios", session="s2")
        self.assertEqual(p.returncode, 2)

    def test_non_build_command_ignored(self):
        p = self._run("git status")
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stderr.strip(), "")

    def test_rate_limited_second_call(self):
        self._run("eas build", session="s3")
        p2 = self._run("eas build", session="s3")           # within interval
        self.assertEqual(p2.returncode, 0)                  # skipped

    def test_off_switch(self):
        p = self._run("eas build", env={"ASC_HEALTH_OFF": "1"})
        self.assertEqual(p.returncode, 0)

    def test_malformed_fails_open(self):
        p = subprocess.run([sys.executable, str(HOOK)], input="nope",
                           text=True, capture_output=True)
        self.assertEqual(p.returncode, 0)


class TestProjectDirResolution(unittest.TestCase):
    """A leading `cd <dir> &&` says where the build ACTUALLY ran.

    Regression cover for the bug measured 2026-08-17: this hook resolved from
    the session cwd, so during a build 293 run it announced "build 278" — the
    session sat in one worktree while the build ran in another. Same class as
    eas-build-version-guard.sh, which carried it from 2026-06-25.
    """

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("asc_trigger", HOOK)
        self.m = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(REPO / "hooks"))
        spec.loader.exec_module(self.m)
        self.real = tempfile.mkdtemp()

    def test_bare_path_wins_over_cwd(self):
        got = self.m._project_dir(f"cd {self.real} && somebuild --platform ios", "/fallback")
        self.assertEqual(got, self.real)

    def test_double_quoted_path(self):
        got = self.m._project_dir(f'cd "{self.real}" && somebuild', "/fallback")
        self.assertEqual(got, self.real)

    def test_single_quoted_path(self):
        got = self.m._project_dir(f"cd '{self.real}' && somebuild", "/fallback")
        self.assertEqual(got, self.real)

    def test_redirect_after_the_command_does_not_confuse_it(self):
        got = self.m._project_dir(f"cd {self.real} && somebuild > /tmp/x.log 2>&1", "/fallback")
        self.assertEqual(got, self.real)

    def test_no_cd_falls_back_to_cwd(self):
        self.assertEqual(self.m._project_dir("somebuild --platform ios", "/fallback"), "/fallback")

    def test_nonexistent_dir_falls_back_rather_than_trusting_the_string(self):
        got = self.m._project_dir("cd /definitely/not/here && somebuild", "/fallback")
        self.assertEqual(got, "/fallback")


if __name__ == "__main__":
    unittest.main()
