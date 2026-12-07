"""The shared-stash guard: block ambiguous stash ops where the stack is shared.

Built after a stash whose ENTIRE content was five file DELETIONS went off four
times across pocketplur's six worktrees. The rule already existed in prose and
was not followed — these cases are what makes it enforceable.
"""
import json, subprocess, sys, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "hooks" / "shared-stash-guard.py"


def run(command: str, cwd: str) -> str:
    payload = json.dumps({"tool_name": "Bash", "cwd": cwd,
                          "tool_input": {"command": command}})
    p = subprocess.run([sys.executable, str(HOOK)], input=payload,
                       capture_output=True, text=True, timeout=20)
    return p.stdout + p.stderr


def blocked(command: str, cwd: str) -> bool:
    return "BLOCKED" in run(command, cwd)


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=True)


class TestSharedStashGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.solo = cls.tmp / "solo"
        cls.solo.mkdir()
        _git("init", "-q", "-b", "main", ".", cwd=cls.solo)
        _git("config", "user.email", "t@t.t", cwd=cls.solo)
        _git("config", "user.name", "t", cwd=cls.solo)
        (cls.solo / "f.txt").write_text("x\n")
        _git("add", "-A", cwd=cls.solo)
        _git("commit", "-qm", "init", cwd=cls.solo)
        # …and a SECOND worktree, which is what makes the stack shared.
        cls.shared = cls.tmp / "shared-wt"
        _git("worktree", "add", "-q", "-b", "side", str(cls.shared), cwd=cls.solo)

    def test_blocks_the_ambiguous_forms_where_the_stack_is_shared(self):
        # Each of these resolves to stash@{0} — whoever's that is.
        for cmd in ("git stash", "git stash pop", "git stash apply",
                    "git stash clear", "git stash pop stash@{1}"):
            self.assertTrue(blocked(cmd, str(self.solo)), cmd)

    def test_allows_reads(self):
        for cmd in ("git stash list", "git stash show -p"):
            self.assertFalse(blocked(cmd, str(self.solo)), cmd)

    def test_allows_the_sanctioned_set_aside_and_recover(self):
        # A tagged push is findable again by its owner; a sha names ONE entry.
        self.assertFalse(blocked('git stash push -u -m "my-tag"', str(self.solo)))
        self.assertFalse(blocked("git stash apply 674a2fe897b961b3", str(self.solo)))

    def test_allows_an_explicit_override(self):
        self.assertFalse(blocked("CLAUDE_STASH_OK=1 git stash pop", str(self.solo)))

    def test_does_NOT_fire_in_a_single_worktree_repo(self):
        # The negative that keeps this guard from being switched off: a sole
        # owner of the stack is doing ordinary, correct git.
        lone = self.tmp / "lone"
        lone.mkdir()
        _git("init", "-q", "-b", "main", ".", cwd=lone)
        self.assertFalse(blocked("git stash pop", str(lone)))

    def test_ignores_unrelated_commands(self):
        for cmd in ("pnpm test", "echo stash", "git status"):
            self.assertFalse(blocked(cmd, str(self.solo)), cmd)

    def test_fails_open_on_a_garbage_payload(self):
        p = subprocess.run([sys.executable, str(HOOK)], input="not json",
                           capture_output=True, text=True, timeout=20)
        self.assertNotIn("BLOCKED", p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
