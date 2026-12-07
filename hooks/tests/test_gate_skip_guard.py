"""A gate may be skipped only after the skip is ESCALATED.

Built 2026-09-03 after a session ran `CLAUDE_MIGRATION_LEDGER_SKIP=1` twice in
one day. The skip was defensible both times and the drift genuinely belonged to
another session — but nothing forced establishing that, and nothing recorded it.
Owner: "a skip that becomes routine is how the next real drift gets waved
through."
"""
import json, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "hooks" / "gate-skip-guard.py"


def run(command: str, home: str | None = None) -> str:
    import os
    env = dict(os.environ)
    if home:
        env["HOME"] = home
    p = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps({"tool_name": "Bash", "cwd": "/x",
                          "tool_input": {"command": command}}),
        capture_output=True, text=True, timeout=20, env=env,
    )
    return p.stdout + p.stderr


def blocked(command: str, home: str | None = None) -> bool:
    return "BLOCKED" in run(command, home)


class TestGateSkipGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # A fake HOME carrying ONE filed task, so "exists" is a real check.
        cls.home = Path(tempfile.mkdtemp())
        board = cls.home / ".claude" / "projects" / "-some-project"
        board.mkdir(parents=True)
        (board / "TASKS.md").write_text(
            "### TASK-relay-mule-migrations-unpushed: prod schema only in an unpushed worktree\n"
        )
        cls.H = str(cls.home)

    def test_blocks_a_bare_skip_of_every_gate(self):
        for var in ("CLAUDE_MIGRATION_LEDGER_SKIP", "CLAUDE_PRODUCTION_GATE_SKIP",
                    "CLAUDE_REVIEW_SKIP", "CLAUDE_ICM_SKIP"):
            self.assertTrue(blocked(f"{var}=1 pnpm check", self.H), var)

    def test_blocks_a_reason_that_is_not_a_filed_artifact(self):
        # Prose is not an artifact — nobody can pick it up.
        self.assertTrue(blocked("CLAUDE_SKIP_REASON=another-sessions-fault CLAUDE_ICM_SKIP=1 x", self.H))
        # A well-formed id that was never filed is the case worth catching:
        # it looks like escalation and is not.
        self.assertTrue(blocked("CLAUDE_SKIP_REASON=TASK-never-filed CLAUDE_ICM_SKIP=1 x", self.H))

    def test_allows_a_skip_that_names_a_FILED_task(self):
        self.assertFalse(blocked(
            "CLAUDE_SKIP_REASON=TASK-relay-mule-migrations-unpushed "
            "CLAUDE_MIGRATION_LEDGER_SKIP=1 pnpm check:migration-ledger", self.H))

    def test_ignores_toggles_that_are_not_verification_suppressions(self):
        # These change how a tool READS, not whether a check ran. A guard that
        # fires on everything gets switched off.
        for cmd in ("CLAUDE_RAW_IMAGES=1 cat a.png",
                    "CLAUDE_LFETCH_BYPASS=1 lfetch https://x",
                    "CLAUDE_EAS_CLOUD_OK=1 eas build",     # has its own guard
                    "CLAUDE_STASH_OK=1 git stash pop"):    # has its own guard
            self.assertFalse(blocked(cmd, self.H), cmd)

    def test_ignores_a_skip_explicitly_turned_OFF(self):
        for v in ("0", "false", ""):
            self.assertFalse(blocked(f"CLAUDE_REVIEW_SKIP={v} pnpm test", self.H), v)

    def test_ignores_ordinary_commands(self):
        for cmd in ("pnpm test", "git status", "echo CLAUDE_"):
            self.assertFalse(blocked(cmd, self.H), cmd)

    def test_fails_open_on_garbage(self):
        p = subprocess.run([sys.executable, str(HOOK)], input="not json",
                           capture_output=True, text=True, timeout=20)
        self.assertNotIn("BLOCKED", p.stdout + p.stderr)

    def test_the_denial_tells_you_what_to_do(self):
        out = run("CLAUDE_MIGRATION_LEDGER_SKIP=1 pnpm check:migration-ledger", self.H)
        # A block that does not name the way through just gets worked around.
        self.assertIn("CLAUDE_SKIP_REASON", out)
        self.assertIn("TASKS.md", out)


    def test_does_NOT_fire_on_a_heredoc_that_DOCUMENTS_the_rule(self):
        """The guard blocked the very commit that shipped it.

        The commit message explained the rule, so the command string contained
        `CLAUDE_MIGRATION_LEDGER_SKIP=1` inside a heredoc — data, not
        something the shell would run. A guard that fires on prose about itself
        is the cry-wolf failure it exists to avoid, and it fired within minutes
        of being wired.
        """
        commit = (
            "git commit -F - <<'MSG'\n"
            "feat: a gate may be skipped only after the skip is escalated\n"
            "\n"
            "    bad:  CLAUDE_MIGRATION_LEDGER_SKIP=1 pnpm check\n"
            "    good: CLAUDE_SKIP_REASON=TASK-foo CLAUDE_MIGRATION_LEDGER_SKIP=1 pnpm check\n"
            "MSG"
        )
        self.assertFalse(blocked(commit, self.H))

    def test_does_NOT_fire_on_a_QUOTED_mention(self):
        # An env assignment cannot be quoted and still take effect, so anything
        # inside quotes is prose about a skip, never a skip.
        for cmd in (
            f"echo 'CLAUDE_MIGRATION_LEDGER_SKIP=1 is now refused'",
            f'echo "use CLAUDE_SKIP_REASON=TASK-x"',
        ):
            self.assertFalse(blocked(cmd, self.H), cmd)

    def test_still_fires_on_the_REAL_inline_form(self):
        # The whole point: stripping data must not blind it to an actual skip.
        self.assertTrue(blocked(f"CLAUDE_MIGRATION_LEDGER_SKIP=1 pnpm check:migration-ledger", self.H))
        self.assertTrue(blocked(f"cd /x && CLAUDE_MIGRATION_LEDGER_SKIP=1 pnpm check", self.H))


    def test_a_valid_reason_does_not_cover_a_LATER_skip_in_a_chain(self):
        """Found by running this against the live guard, minutes after wiring.

        A compound command runs several commands, each with its OWN inline env.
        Scanning the whole string let a filed reason on the first command
        satisfy an unrelated skip on a later one — printing output that should
        have been blocked.
        """
        chain = (
            f"CLAUDE_SKIP_REASON=TASK-relay-mule-migrations-unpushed CLAUDE_MIGRATION_LEDGER_SKIP=1 echo a"
            f" ; CLAUDE_ICM_SKIP=1 echo b"
        )
        self.assertTrue(blocked(chain, self.H))

    def test_each_segment_is_judged_on_its_own_reason(self):
        # Two skips, each properly escalated in its own segment → allowed.
        ok = (
            f"CLAUDE_SKIP_REASON=TASK-relay-mule-migrations-unpushed CLAUDE_MIGRATION_LEDGER_SKIP=1 echo a"
            f" && CLAUDE_SKIP_REASON=TASK-relay-mule-migrations-unpushed CLAUDE_ICM_SKIP=1 echo b"
        )
        self.assertFalse(blocked(ok, self.H))


if __name__ == "__main__":
    unittest.main()
