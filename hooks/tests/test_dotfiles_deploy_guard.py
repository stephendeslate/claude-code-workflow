"""The deploy guard: ~/dotfiles main moves only by fast-forward; the crontab
only through cron/dev.crontab.

2026-11-12: three sessions committed onto evo's live ~/dotfiles main and left
it unpushed, and a `crontab <file>` reload silently dropped a job that lived in
the live table only. Both rules already existed in prose.
"""
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "hooks" / "dotfiles-deploy-guard.py"


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=True)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp()).resolve()
        cls.live = cls.tmp / "dotfiles"
        cls.live.mkdir()
        _git("init", "-q", "-b", "main", ".", cwd=cls.live)
        _git("config", "user.email", "t@t.t", cwd=cls.live)
        _git("config", "user.name", "t", cwd=cls.live)
        (cls.live / "f").write_text("x\n")
        _git("add", "-A", cwd=cls.live)
        _git("commit", "-qm", "init", cwd=cls.live)
        cls.wt = cls.tmp / "wt"
        _git("worktree", "add", "-q", "-b", "fix/x", str(cls.wt), cwd=cls.live)
        cls.other = cls.tmp / "other"
        cls.other.mkdir()
        _git("init", "-q", "-b", "main", ".", cwd=cls.other)

    def out(self, command, cwd=None):
        payload = json.dumps({"tool_name": "Bash", "cwd": str(cwd or self.tmp),
                              "tool_input": {"command": command}})
        env = dict(os.environ, DOTFILES_GUARD_ROOT=str(self.live))
        p = subprocess.run([sys.executable, str(HOOK)], input=payload, env=env,
                           capture_output=True, text=True, timeout=20)
        return p.stdout + p.stderr

    def blocked(self, command, cwd=None):
        return "BLOCKED" in self.out(command, cwd)


class TestLiveMain(Base):
    def test_blocks_history_changes_on_live_main(self):
        for cmd in ('git commit -m "x"', "git commit -am x", "git merge fix/x",
                    "git rebase origin/main", "git cherry-pick abc1234",
                    "git revert HEAD", "git am p.patch"):
            self.assertTrue(self.blocked(cmd, self.live), cmd)

    def test_finds_the_live_checkout_through_dash_C_and_cd(self):
        self.assertTrue(self.blocked(f'git -C {self.live} commit -m x'))
        self.assertTrue(self.blocked(f'cd {self.live} && git add -A && git commit -qm x'))
        self.assertTrue(self.blocked(f'cd {self.live}; git status; git commit -m x'))

    def test_leaves_the_sanctioned_paths_alone(self):
        for cmd in ("git pull --ff-only", "git merge --ff-only origin/main",
                    "git status", "git log --oneline -3", "git fetch -q",
                    "git rebase --abort", f"git worktree add -b fix/y {self.tmp}/y origin/main"):
            self.assertFalse(self.blocked(cmd, self.live), cmd)

    def test_a_worktree_or_another_repo_is_not_the_live_checkout(self):
        self.assertFalse(self.blocked('git commit -m x', self.wt))
        self.assertFalse(self.blocked(f'git -C {self.wt} commit -m x'))
        self.assertFalse(self.blocked('git commit -m x', self.other))
        # cd elsewhere AFTER starting in the live checkout
        self.assertFalse(self.blocked(f'cd {self.wt} && git commit -m x', self.live))

    def test_the_escape_and_mentions_in_text(self):
        self.assertFalse(self.blocked('CLAUDE_DOTFILES_MAIN_OK=1 git commit -m x', self.live))
        self.assertFalse(self.blocked('echo "never git commit on main"', self.live))
        self.assertFalse(self.blocked('grep -n "git commit" notes.md', self.live))

    def test_home_variable_paths_are_expanded(self):
        env_home = str(self.live.parent)
        cmds = ['git -C "$HOME/dotfiles" commit -m x', 'cd "$HOME/dotfiles" && git commit -m x']
        for cmd in cmds:
            payload = json.dumps({"tool_name": "Bash", "cwd": str(self.other),
                                  "tool_input": {"command": cmd}})
            env = dict(os.environ, DOTFILES_GUARD_ROOT=str(self.live), HOME=env_home)
            p = subprocess.run([sys.executable, str(HOOK)], input=payload, env=env,
                               capture_output=True, text=True, timeout=20)
            self.assertIn("BLOCKED", p.stdout + p.stderr, cmd)

    def test_git_dir_names_the_repo(self):
        self.assertTrue(self.blocked(f"git --git-dir {self.live}/.git --work-tree {self.live} commit -m x"))
        self.assertFalse(self.blocked(f"git --git-dir {self.wt}/.git commit -m x", self.live))

    def test_a_branch_other_than_main_in_the_live_checkout_is_fine(self):
        _git("checkout", "-q", "-b", "side", cwd=self.live)
        try:
            self.assertFalse(self.blocked('git commit -m x', self.live))
        finally:
            _git("checkout", "-q", "main", cwd=self.live)


class TestCrontab(Base):
    def test_blocks_writes(self):
        for cmd in ("crontab cron/dev.crontab", "crontab ~/dotfiles/cron/dev.crontab",
                    "crontab -e", "crontab -r", "crontab - < x",
                    "(crontab -l; echo '0 7 * * 2 job') | crontab -",
                    "sudo crontab -u dev f", "cd ~/dotfiles && crontab cron/dev.crontab",
                    "/usr/bin/crontab f"):
            self.assertTrue(self.blocked(cmd), cmd)

    def test_prose_about_crontab_is_not_a_command(self):
        for cmd in ('git commit -m "guard: block raw writes (crontab <file> replaces the table)"',
                    'git commit -m x -m "Runs nightly; crontab entry added"',
                    'gh pr create --body "a\n| crontab | raw writes |"',
                    "cat <<EOF > notes.md\nrun; crontab file\nEOF",
                    "crontab-guru '0 7 * * 2'"):
            self.assertFalse(self.blocked(cmd, self.other), cmd)
        # A heredoc fed to a shell, and a substitution inside quotes, ARE commands.
        for cmd in (f"bash -s <<EOF\ngit -C {self.live} commit -m x\nEOF",
                    f"ssh evo <<'EOF'\ncrontab f\nEOF",
                    f'echo "$(git -C {self.live} commit -m x)"',
                    f'echo "`git -C {self.live} commit -m x`"',
                    f"cat <<< foo\ngit -C {self.live} commit -m x"):
            self.assertTrue(self.blocked(cmd, self.other), cmd)
        # …while a real command after a heredoc is still seen.
        self.assertTrue(self.blocked("cat <<EOF > f\nx\nEOF\ncrontab f", self.other))

    def test_allows_reads_and_mentions(self):
        for cmd in ("crontab -l", "crontab -l | grep sentinel", "crontab -u dev -l",
                    "dotfiles crontab", "dotfiles crontab apply",
                    "grep crontab cron/dev.crontab", 'echo "use crontab -l"',
                    "CLAUDE_CRONTAB_OK=1 crontab f"):
            self.assertFalse(self.blocked(cmd), cmd)

    def test_other_tools_pass_through(self):
        payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": "/x"}})
        p = subprocess.run([sys.executable, str(HOOK)], input=payload,
                           capture_output=True, text=True, timeout=20)
        self.assertNotIn("BLOCKED", p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
