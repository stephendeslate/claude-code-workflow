import json, os, subprocess, sys, tempfile, textwrap, time, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "hooks" / "rally-fieldtest-trigger.py"


class TestRallyTrigger(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        # a stub rally-fieldtest that records that it was invoked with which args
        self.marker = self.tmp / "invoked"
        self.stub = self.tmp / "rally-fieldtest"
        self.stub.write_text(textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import sys
            open({str(self.marker)!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")
        """))
        self.stub.chmod(0o755)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, command, env=None):
        evt = {"tool_name": "Bash", "hook_event_name": "PostToolUse",
               "cwd": str(self.tmp), "tool_input": {"command": command}}
        e = {**os.environ, "RALLY_FIELDTEST_BIN": str(self.stub), **(env or {})}
        p = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(evt),
                           text=True, capture_output=True, env=e)
        self._wait_marker()  # detached child needs a moment to write the marker
        return p

    def _wait_marker(self, timeout=3.0):
        # Under full-suite load the detached child can take >0.2 s to start;
        # a fixed sleep made these tests flaky (2026-11-02). Poll instead.
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.marker.exists():
                return
            time.sleep(0.05)

    def _invoked(self):
        return self.marker.read_text() if self.marker.exists() else ""

    def test_build_command_invokes_auto(self):
        self._run("eas build --platform ios --profile preview")
        self.assertIn("auto", self._invoked())

    def test_install_command_invokes_auto(self):
        self._run("xcrun devicectl device install app --device X build.app")
        self.assertIn("auto", self._invoked())

    def test_non_build_command_does_not_invoke(self):
        self._run("git status && pnpm test")
        self.assertEqual(self._invoked(), "")

    def test_off_switch(self):
        self._run("eas build --profile production", env={"RALLY_FIELDTEST_OFF": "1"})
        self.assertEqual(self._invoked(), "")

    def test_non_bash_tool_ignored(self):
        evt = {"tool_name": "Read", "hook_event_name": "PostToolUse",
               "cwd": str(self.tmp), "tool_input": {"file_path": "eas build"}}
        subprocess.run([sys.executable, str(HOOK)], input=json.dumps(evt), text=True,
                       capture_output=True,
                       env={**os.environ, "RALLY_FIELDTEST_BIN": str(self.stub)})
        time.sleep(0.3)  # negative case: nothing to poll for
        self.assertEqual(self._invoked(), "")

    def test_malformed_fails_open(self):
        p = subprocess.run([sys.executable, str(HOOK)], input="nope",
                           text=True, capture_output=True)
        self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
