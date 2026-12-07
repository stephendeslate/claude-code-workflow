import importlib.util, json, os, subprocess, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "steward-open-items.py"
spec = importlib.util.spec_from_file_location("steward_open_items", HOOK)
soi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(soi)

NOW = datetime(2026, 11, 28, 22, 0, tzinfo=timezone.utc)


def board(*items):
    return "# TASKS\n\n" + "\n".join(items)


def item(tid, status="in-progress", owner="sid-1 — steward session", wait=None):
    s = f"### {tid}: something\n- **Status:** {status}\n- **Owner:** {owner}\n- **Files:** x\n"
    return s + (f"- **Waiting on:** {wait}\n" if wait is not None else "")


def run(text, alive=(), questions=None):
    return soi.unresolved(text, now=NOW, pid_alive=lambda p: p in alive, questions=questions or {})


class Rule(unittest.TestCase):
    def test_open_steward_item_with_no_wait_blocks(self):
        self.assertEqual(run(board(item("TASK-a"))), ["TASK-a: no `Waiting on:` line"])

    def test_done_blocked_open_and_other_owners_do_not_count(self):
        text = board(item("TASK-d", status="done"), item("TASK-b", status="blocked"),
                     item("TASK-o", status="open"), item("TASK-x", owner="sid-9 — telemetry session"))
        self.assertEqual(run(text), [])

    def test_an_earlier_steward_sessions_item_still_counts(self):
        self.assertEqual(len(run(board(item("TASK-old", owner="old-sid — steward, rotated")))), 1)

    def test_pid_wait_is_checked_not_trusted(self):
        self.assertEqual(run(board(item("TASK-a", wait="pid 42 (gate #1522)")), alive={42}), [])
        self.assertEqual(run(board(item("TASK-a", wait="pid 42 (gate #1522)"))), ["TASK-a: pid 42 has exited"])

    def test_question_wait_lives_only_while_unanswered(self):
        q = {"pr:1:abc": {"askedAt": "x", "answeredAt": None}, "pr:2:def": {"askedAt": "x", "answeredAt": "y"}}
        self.assertEqual(run(board(item("TASK-a", wait="question pr:1:abc")), questions=q), [])
        self.assertIn("was answered", run(board(item("TASK-a", wait="question pr:2:def")), questions=q)[0])
        self.assertIn("not in steward.json", run(board(item("TASK-a", wait="question nope")), questions=q)[0])

    def test_until_must_be_future_zoned_and_within_a_day(self):
        ok = (NOW + timedelta(hours=5)).isoformat()
        self.assertEqual(run(board(item("TASK-a", wait=f"until {ok} (agent run)"))), [])
        self.assertIn("has passed", run(board(item("TASK-a", wait=f"until {(NOW - timedelta(minutes=1)).isoformat()}")))[0])
        self.assertIn("more than 24 h", run(board(item("TASK-a", wait=f"until {(NOW + timedelta(hours=25)).isoformat()}")))[0])
        self.assertIn("no timezone", run(board(item("TASK-a", wait="until 2026-11-29T03:20")))[0])

    def test_prose_is_not_a_wait(self):
        self.assertIn("not a checkable wait", run(board(item("TASK-a", wait="waiting on CI")))[0])

    def test_a_section_heading_ends_an_item(self):
        text = board(item("TASK-a", wait="pid 1"), "## Done\n- **Status:** in-progress\n")
        self.assertEqual(run(text, alive={1}), [])


class Hook(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        (self.d / "steward.json").write_text(json.dumps({"keys": {}}))
        self.tasks = self.d / "TASKS.md"

    def call(self, mode="steward"):
        env = {**os.environ, "PP_STEWARD_TASKS": str(self.tasks), "PP_STEWARD_STATE": str(self.d), "HOME": str(self.d)}
        env.pop("PP_AGENT_MODE", None)
        if mode:
            env["PP_AGENT_MODE"] = mode
        (self.d / ".claude").mkdir(exist_ok=True)
        p = subprocess.run([sys.executable, str(HOOK)], input='{"session_id":"s"}', capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else None

    def test_not_a_steward_session_never_blocks(self):
        self.tasks.write_text(board(item("TASK-a")))
        self.assertIsNone(self.call(mode=None))
        self.assertIsNone(self.call(mode="agent"))

    def test_blocks_naming_the_item_then_lets_through_after_three_identical_blocks(self):
        self.tasks.write_text(board(item("TASK-a")))
        for _ in range(3):
            out = self.call()
            self.assertEqual(out["decision"], "block")
            self.assertIn("TASK-a", out["reason"])
        self.assertIsNone(self.call())
        self.assertIn("steward-open-items", (self.d / ".claude/anomalies.log").read_text())

    def test_clean_board_allows_and_a_missing_board_fails_open(self):
        self.tasks.write_text(board(item("TASK-a", status="done")))
        self.assertIsNone(self.call())
        self.tasks.unlink()
        self.assertIsNone(self.call())


class PidOwnership(unittest.TestCase):
    """Review L1: a pid wait must be work this session started, not any live process."""
    def test_a_child_of_this_claude_counts_and_ancestors_do_not(self):
        # Under test there may be no `claude` ancestor at all: then nothing counts, which is the
        # fail-safe direction for a wait (the stop is blocked, never wrongly allowed).
        mine = soi._ancestors(os.getpid())
        self.assertFalse(soi._pid_alive(1))
        for a in mine:
            self.assertFalse(soi._pid_alive(a), f"ancestor {a} must not be a wait")
        self.assertFalse(soi._pid_alive(os.getpid()))
        self.assertFalse(soi._pid_alive(2**22 + 12345))
        child = subprocess.Popen(["sleep", "5"])
        try:
            has_claude = any(soi._comm(a) == "claude" for a in mine)
            self.assertEqual(soi._pid_alive(child.pid), has_claude)
        finally:
            child.kill(); child.wait()


if __name__ == "__main__":
    unittest.main()
