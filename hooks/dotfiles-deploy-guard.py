#!/usr/bin/env python3
"""Keep ~/dotfiles deploy-only and the crontab owned by cron/dev.crontab.

WHY THIS IS A HOOK AND NOT A RULE. "Branch, PR, merge" was already the rule
(CLAUDE.md, map/processes/change-the-dotfiles.md). On 2026-11-12 it failed
twice in one morning, both times by sessions doing reasonable things:

  * Three sessions committed straight onto `main` in evo's ~/dotfiles, the
    checkout every hook, healer and cron runs from, and left the commits
    unpushed. Evo diverged from origin, a merged PR could not fast-forward,
    and the origin-parity healer (clean fast-forwards only) could do nothing.
  * One session appended a weekly job to the LIVE crontab only; another then
    loaded `crontab cron/dev.crontab` from a branch, and `crontab <file>`
    replaces the whole table. The job vanished without a word.

A rule gated on the model remembering it trends to zero adoption. Wire it.

WHAT IT BLOCKS, deliberately narrow (a guard that cries wolf gets removed):
  * In the PRIMARY ~/dotfiles checkout, while on main/master: `git commit`,
    `merge` (unless --ff-only), `rebase`, `cherry-pick`, `revert`, `am`.
    A linked worktree, any other repo, a branch other than main: untouched.
    `git pull --ff-only` (how evo takes merged work) is untouched.
  * Any `crontab` invocation in command position except a listing (`-l`).
    The table is changed by editing cron/dev.crontab on a branch, merging,
    then `dotfiles crontab apply`, which refuses to drop live-only lines.

  * `gh pr merge` (or a GitHub MCP merge tool) on sjd-labs/dotfiles unless
    `dotfiles gate` passed on that PR's head commit (the local CI; Actions is
    off since 2026-11-17 and the workflow was removed 2026-11-28). 2026-11-13: #44 merged with 3 failing
    tests (a cron line without the inventory/map regenerated); evo's doctor
    failed and the phone was paged. The plan has no branch protection, so
    this hook is the only thing between a red PR and main.
  * `git push` from a dotfiles checkout whose docs/INVENTORY.md or map is
    stale (`dotfiles inventory --check` / `dotfiles map --check` fail there),
    so a red gate is caught before the PR exists. Deletes are not checked.
    It reads the WORKING TREE, not the commits being pushed: regenerated but
    uncommitted docs pass (the merge guard still catches that PR), and an
    unrelated uncommitted edit can block (use the escape).
  * `git push` whose explicit refspec lands on main/master of sjd-labs/dotfiles
    (`git push origin fix/x:main`): that skips the PR and its gate entirely.
  * `gh api ... pulls/<n>/merge` is treated like `gh pr merge <n>`.
  * `--auto` is NOT exempt: with no branch protection auto-merge merges at once.

Escapes, in the command: CLAUDE_DOTFILES_MAIN_OK=1 / CLAUDE_CRONTAB_OK=1 /
CLAUDE_RED_MERGE_OK=1 / CLAUDE_STALE_DOCS_OK=1.
Fail-open on anything unexpected (GitHub unreachable included): this must
never block real work.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib  # noqa: E402

# A command starts at the beginning or after a separator; optional sudo/env.
_CMD_START = r"(?:^|[;&|(\n`]|&&|\|\|)\s*(?:sudo\s+(?:-\S+\s+)*)?(?:\w+=\S*\s+)*"
_CRONTAB_RE = re.compile(_CMD_START + r"(?:[\w./~-]*/)?crontab(?=\s|$|[;&|)])(?P<rest>[^;&|\n]*)")
_GIT_RE = re.compile(_CMD_START + r"git\b(?P<rest>[^;&|\n]*)")
_CD_RE = re.compile(r"(?:^|[;&|(\n]|&&)\s*cd\s+(?P<dir>[^;&|\n]+)")

_GH_MERGE_RE = re.compile(_CMD_START + r"(?:[\w./~-]*/)?gh\s+pr\s+merge\b(?P<rest>[^;&|\n]*)")
_PR_URL = re.compile(r"github\.com[/:]([\w.-]+/[\w.-]+?)/pull/(\d+)")
# github.com URLs, and scp-style remotes through an ssh host alias (git@github-x:o/r.git).
_REMOTE = re.compile(r"(?:github\.com[/:]|^[^@/\s]+@[^:/\s]+:|^ssh://[^/\s]+/)([\w.-]+/[\w.-]+?)(?:\.git)?/?$")
_GH_API_RE = re.compile(_CMD_START + r"(?:[\w./~-]*/)?gh\s+api\b(?P<rest>[^;&|\n]*)")
_API_MERGE_PATH = re.compile(r"repos/([\w.-]+/[\w.-]+)/pulls/(\d+)/merge\b")

# Network and subprocess calls share one budget, well under the 20 s hook timeout in
# settings.json: a killed hook lets the command run, so running out must fail open.
_DEADLINE = time.monotonic() + 14.0


def _left(cap: float) -> float:
    return max(0.5, min(cap, _DEADLINE - time.monotonic()))
# `gh pr merge` flags that take a value (so the value is not the PR argument).
# `git push` options that take a separate value (so the value is not a remote or refspec).
_PUSH_VALUED = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
_MERGE_VALUED = {"-b", "--body", "-F", "--body-file", "-t", "--subject",
                 "--match-head-commit", "-A", "--author-email"}

_MUTATING = {"commit", "merge", "rebase", "cherry-pick", "revert", "am"}
# `<<` (not the `<<<` here-string), optional `-`, optional quoted tag.
_HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
# A heredoc fed to one of these is a SCRIPT, not prose: its body is checked.
_SHELLS = {"bash", "sh", "zsh", "dash", "ssh", "sudo", "env", "xargs", "eval"}


def _feeds_a_shell(cmd: str, at: int) -> bool:
    line_start = cmd.rfind("\n", 0, at) + 1
    seg = re.split(r"[;&|(]|&&|\|\|", cmd[line_start:at])[-1].split()
    return bool(seg) and os.path.basename(seg[0]) in _SHELLS


def _mask(cmd: str) -> str:
    """Same length as `cmd`, with heredoc bodies and quoted text blanked to 'x'.

    Separators and the word `crontab` inside a commit message, a PR body or a
    heredoc are prose, not commands; matching runs on this mask, and argument
    values are then read from the ORIGINAL at the same offsets. Not masked,
    because they ARE commands: a heredoc fed to a shell (`bash -s <<EOF`,
    `ssh host <<EOF`), and `$(...)` / backticks inside double quotes."""
    out = list(cmd)
    for m in _HEREDOC.finditer(cmd):
        if _feeds_a_shell(cmd, m.start()):
            continue
        start = cmd.find("\n", m.end())
        if start < 0:
            continue
        tag, pos = m.group(2), start + 1
        while pos <= len(cmd):
            nl = cmd.find("\n", pos)
            line = cmd[pos: nl if nl >= 0 else len(cmd)]
            if line.strip() == tag:
                break
            for i in range(pos, nl if nl >= 0 else len(cmd)):
                out[i] = "x"
            if nl < 0:
                break
            pos = nl + 1
    quote, i = None, 0
    while i < len(out):
        c = out[i]
        if quote is None:
            if c in "'\"":
                quote = c
        elif c == quote:
            quote = None
        elif quote == '"' and c == "$" and i + 1 < len(out) and out[i + 1] == "(":
            depth, i = 1, i + 2          # command substitution: leave it visible
            while i < len(out) and depth:
                depth += {"(": 1, ")": -1}.get(out[i], 0)
                i += 1
            continue
        elif quote == '"' and c == "`":
            close = "".join(out).find("`", i + 1)
            i = (close + 1) if close > 0 else len(out)
            continue
        elif quote == '"' and c == "\\" and i + 1 < len(out):
            out[i] = out[i + 1] = "x"; i += 2; continue
        elif c != "\n":
            out[i] = "x"
        i += 1
    return "".join(out)


def _root() -> Path | None:
    raw = os.environ.get("DOTFILES_GUARD_ROOT") or os.path.expanduser("~/dotfiles")
    try:
        return Path(raw).resolve()
    except Exception:
        return None


def _git_target(rest: str) -> tuple[str | None, str | None, list]:
    """(the -C dir if any, the subcommand, its args) from the text after `git`."""
    try:
        toks = shlex.split(rest)
    except ValueError:
        toks = rest.split()
    cdir = None
    i = 0
    while i < len(toks) and toks[i].startswith("-"):
        if toks[i] == "-C" and i + 1 < len(toks):
            cdir = toks[i + 1]; i += 2; continue
        if toks[i] in ("--git-dir", "--work-tree") and i + 1 < len(toks):
            d = toks[i + 1]
            cdir = d[:-5] if d.rstrip("/").endswith("/.git") and toks[i] == "--git-dir" else d
            i += 2; continue
        if toks[i].startswith(("--git-dir=", "--work-tree=")):
            d = toks[i].split("=", 1)[1]
            cdir = d.rstrip("/")[:-5] if d.rstrip("/").endswith("/.git") else d
            i += 1; continue
        if toks[i] == "-c" and i + 1 < len(toks):
            i += 2; continue
        i += 1
    if i >= len(toks):
        return cdir, None, []
    return cdir, toks[i], toks[i + 1:]


def _expand(d: str, base: str) -> str:
    d = os.path.expandvars(os.path.expanduser(d.strip().strip("'\"")))
    return d if os.path.isabs(d) else os.path.join(base or ".", d)


def _on_live_main(directory: str) -> bool:
    root = _root()
    if root is None:
        return False
    try:
        top = subprocess.run(["git", "-C", directory, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=_left(5))
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != root:
            return False
        br = subprocess.run(["git", "-C", directory, "rev-parse", "--abbrev-ref", "HEAD"],
                            capture_output=True, text=True, timeout=_left(5))
        return br.stdout.strip() in ("main", "master")
    except Exception:
        return False


def _where(cmd: str, masked: str, start: int, cwd: str, cdir: str | None = None) -> str:
    """Where a command at `start` runs: -C wins, else the last `cd` before it, else cwd."""
    where = cwd
    cds = list(_CD_RE.finditer(masked[:start]))
    if cds:
        c = cds[-1]
        where = _expand(cmd[c.start("dir"):c.end("dir")], cwd)
    if cdir:
        where = _expand(cdir, where)
    return where


def _guarded_repo() -> str:
    return (os.environ.get("DOTFILES_GUARD_REPO") or "sjd-labs/dotfiles").lower()


def _origin_repo(directory: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", directory, "remote", "get-url", "origin"],
                           capture_output=True, text=True, timeout=_left(3))
    except Exception:
        return None
    m = _REMOTE.search(r.stdout.strip()) if r.returncode == 0 else None
    return m.group(1).lower() if m else None


def _red_checks(repo: str, pr: str | None, where: str) -> list[str] | None:
    """Why the PR may not merge: its head commit has no passing local gate.
    [] = gated green; None when it cannot be told (GitHub unreachable, no
    such PR): fail open.

    GitHub Actions is off (owner, 2026-11-17 / 2026-11-28), so this no longer
    asks GitHub for checks. It asks GitHub only for the PR's head commit and
    looks for the stamp `dotfiles gate` wrote for exactly that commit
    (lib/dotfiles_gate.py)."""
    gh = os.environ.get("DOTFILES_GUARD_GH") or "gh"
    args = [gh, "pr", "view"] + ([pr, "-R", repo] if pr else []) + ["--json", "headRefOid,baseRefOid"]
    try:
        if time.monotonic() > _DEADLINE:
            return None
        r = subprocess.run(args, capture_output=True, text=True, timeout=_left(8),
                           cwd=where if where and os.path.isdir(where) else None)
        pr_json = json.loads(r.stdout) if r.returncode == 0 else {}
        sha, base = pr_json.get("headRefOid"), pr_json.get("baseRefOid")
    except Exception:
        return None
    if not sha:
        return None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
        import dotfiles_gate as dg
    except Exception:
        return None
    if not base:
        # A head without a base would skip the check below (passed(main=None)
        # accepts any stamp), so it is refused rather than waved through.
        return [f"GitHub gave the head {sha[:12]} but no base commit; cannot tell what it merges onto"]
    # Gated against the main it would merge onto: a stamp from before main
    # moved is not what a rebase merge produces (review 2026-11-28).
    if dg.passed(sha, main=base):
        return []
    failed = dg.failed_steps(sha)
    if failed:
        return [f"`dotfiles gate` FAILED on {sha[:12]} ({', '.join(failed)})"]
    if dg.passed(sha):
        was = dg.stamped_main(sha) or "?"
        return [f"gated against main {was[:12]}, but main is now {(base or '?')[:12]}; "
                "merge main into the branch, push, and gate again"]
    return [f"no passing `dotfiles gate` for its head {sha[:12]}"]


def _merge_targets(cmd: str, cwd: str):
    """(repo, pr, where) for each `gh pr merge` in command position."""
    masked = _mask(cmd)
    for m in _GH_MERGE_RE.finditer(masked):
        rest = cmd[m.start("rest"):m.end("rest")]
        try:
            toks = shlex.split(rest)
        except ValueError:
            toks = rest.split()
        repo = pr = None
        disabling = False
        i = 0
        while i < len(toks):
            t = toks[i]
            if t in ("-R", "--repo") and i + 1 < len(toks):
                repo = toks[i + 1]; i += 2; continue
            if t.startswith("--repo="):
                repo = t.split("=", 1)[1]; i += 1; continue
            if t in _MERGE_VALUED:
                i += 2; continue
            if t == "--disable-auto":
                disabling = True
            if not t.startswith("-") and pr is None:
                pr = t
            i += 1
        if disabling:
            continue   # turning auto-merge OFF is the safe direction
        if pr:
            u = _PR_URL.search(pr)
            if u:
                repo, pr = u.group(1), u.group(2)
        where = _where(cmd, masked, m.start(), cwd)
        if repo:
            rm = _REMOTE.search(repo)
            repo = (rm.group(1) if rm else repo).lower()
        else:
            repo = _origin_repo(where)
        yield repo, pr, where


def _push_to_main(cmd: str, cwd: str) -> bool:
    """An explicit refspec pushing onto main/master of the guarded repo."""
    masked = _mask(cmd)
    for m in _GIT_RE.finditer(masked):
        cdir, sub, args = _git_target(cmd[m.start("rest"):m.end("rest")])
        if sub != "push":
            continue
        pos, i = [], 0
        while i < len(args):
            if args[i] in _PUSH_VALUED:
                i += 2; continue
            if not args[i].startswith("-"):
                pos.append(args[i])
            i += 1
        if len(pos) < 2:
            continue   # bare `git push` / `git push origin`: the branch's own upstream
        remote, refspecs = pos[0], pos[1:]
        dsts = [r.lstrip("+").split(":", 1)[1] if ":" in r else r.lstrip("+") for r in refspecs]
        if not any(d in ("main", "master", "refs/heads/main", "refs/heads/master") for d in dsts):
            continue
        where = _where(cmd, masked, m.start(), cwd, cdir)
        rm = _REMOTE.search(remote)
        repo = rm.group(1).lower() if rm else None
        if repo is None:
            try:
                r = subprocess.run(["git", "-C", where, "remote", "get-url", remote],
                                   capture_output=True, text=True, timeout=_left(3))
                rm = _REMOTE.search(r.stdout.strip()) if r.returncode == 0 else None
                repo = rm.group(1).lower() if rm else None
            except Exception:
                repo = None
        if repo == _guarded_repo():
            return True
    return False


def _merge_block(cmd: str, cwd: str) -> tuple[str, list[str]] | None:
    for m in _GH_API_RE.finditer(_mask(cmd)):
        rest = cmd[m.start("rest"):m.end("rest")]
        a = _API_MERGE_PATH.search(rest)
        # Only a PUT merges; a GET on the same path asks "is it merged?".
        if a and re.search(r"(?:-X|--method)(?:\s+|=)['\"]?PUT\b", rest, re.I) and a.group(1).lower() == _guarded_repo():
            red = _red_checks(a.group(1).lower(), a.group(2), cwd)
            if red:
                return a.group(2), red
    for repo, pr, where in _merge_targets(cmd, cwd):
        if repo != _guarded_repo():
            continue
        red = _red_checks(repo, pr, where)
        if red:
            return pr or "(this branch's PR)", red
    return None


def _merge_deny(repo: str, pr: str, red: list[str]) -> None:
    hooklib.deny(
        f"BLOCKED: merging {repo} PR {pr} without a green local gate: " + ", ".join(red)
        + ".\nThere is no hosted CI (GitHub Actions is off) and no branch protection, so "
        "this is the only thing between a red PR and main; 2026-11-13 #44 merged red and "
        "the phone was paged (inventory-fresh, map-fresh).\n"
        "Instead, in the PR's worktree with everything committed and pushed:\n"
        "  • `./bin/dotfiles gate` (tests + inventory/map checks; a pass is recorded for that commit)\n"
        "  • red? `./bin/dotfiles inventory`, `./bin/dotfiles map`, fix the tests, commit, "
        "push, gate again, then merge\n"
        "Deliberate anyway? Prefix the command with CLAUDE_RED_MERGE_OK=1.")


def _stale_docs(cmd: str, cwd: str) -> list[str] | None:
    """Stale generated docs in the dotfiles checkout a `git push` pushes from."""
    masked = _mask(cmd)
    for m in _GIT_RE.finditer(masked):
        cdir, sub, args = _git_target(cmd[m.start("rest"):m.end("rest")])
        if sub != "push":
            continue
        if any(a in ("--delete", "-d") or a.startswith(":") for a in args):
            continue
        where = _where(cmd, masked, m.start(), cwd, cdir)
        try:
            top = subprocess.run(["git", "-C", where, "rev-parse", "--show-toplevel"],
                                 capture_output=True, text=True, timeout=_left(3))
        except Exception:
            continue
        if top.returncode != 0:
            continue
        top_dir = Path(top.stdout.strip())
        tool = top_dir / "bin" / "dotfiles"
        if _origin_repo(str(top_dir)) != _guarded_repo() or not tool.is_file():
            continue
        stale = []
        for what in ("inventory", "map"):
            if time.monotonic() > _DEADLINE:
                break
            try:
                r = subprocess.run([sys.executable, str(tool), what, "--check"],
                                   capture_output=True, text=True, timeout=_left(4), cwd=top_dir)
            except Exception:
                continue
            if r.returncode != 0:
                stale.append(what)
        if stale:
            return stale
    return None


def _git_block(cmd: str, cwd: str) -> str | None:
    masked = _mask(cmd)
    for m in _GIT_RE.finditer(masked):
        cdir, sub, args = _git_target(cmd[m.start("rest"):m.end("rest")])
        if sub not in _MUTATING:
            continue
        if sub == "merge" and "--ff-only" in args:
            continue
        if sub in ("rebase", "cherry-pick", "revert", "am", "merge") and any(
                a in ("--abort", "--quit", "--skip", "--continue") for a in args):
            continue  # finishing or backing out of something already started
        where = _where(cmd, masked, m.start(), cwd, cdir)
        if _on_live_main(where):
            return sub
    return None


def _crontab_block(cmd: str) -> bool:
    for m in _CRONTAB_RE.finditer(_mask(cmd)):
        rest = cmd[m.start("rest"):m.end("rest")]
        try:
            toks = shlex.split(rest)
        except ValueError:
            toks = rest.split()
        if "-l" in toks:
            continue
        return True
    return False


def main() -> None:
    ev = hooklib.read_event()
    if ev is None:
        hooklib.passthrough(); return
    name = ev.tool_name or ""
    if name.startswith("mcp__") and name.endswith("merge_pull_request"):
        ti = ev.tool_input
        repo = f"{ti.get('owner', '')}/{ti.get('repo', '')}".lower()
        pr = ti.get("pullNumber", ti.get("pull_number"))
        if repo == _guarded_repo() and pr is not None:
            red = _red_checks(repo, str(pr), ev.cwd)
            if red:
                _merge_deny(repo, str(pr), red); return
        hooklib.passthrough(); return
    if name != "Bash":
        hooklib.passthrough(); return
    cmd = ev.command or ""

    if "crontab" in cmd and "CLAUDE_CRONTAB_OK=1" not in cmd and _crontab_block(cmd):
        hooklib.deny(
            "BLOCKED: a direct `crontab` write. `crontab <file>` / `crontab -` replace the "
            "WHOLE table, and the live table can hold jobs the file does not "
            "(2026-11-12: a weekly pocketplur job vanished this way).\n"
            "Instead:\n"
            "  • change cron/dev.crontab on a branch (a worktree), open a PR, merge it\n"
            "  • then on evo: `dotfiles crontab` (shows the drift) and "
            "`dotfiles crontab apply` (refuses to drop lines only the live table has)\n"
            "  • reading is fine: `crontab -l`\n"
            "Deliberate anyway? Prefix the command with CLAUDE_CRONTAB_OK=1.")
        return

    if "git" in cmd and "CLAUDE_DOTFILES_MAIN_OK=1" not in cmd:
        sub = _git_block(cmd, ev.cwd)
        if sub:
            hooklib.deny(
                f"BLOCKED: `git {sub}` on main in the live ~/dotfiles checkout. Every hook, "
                "healer and cron runs from it, and it only ever moves by fast-forward to "
                "origin/main (2026-11-12: three sessions' unpushed commits here made evo "
                "diverge, and a merged PR could not land).\n"
                "Instead:\n"
                "  • `git -C ~/dotfiles worktree add -b <fix/name> <dir> origin/main`, work "
                "there, push, `gh pr create`, `gh pr merge --rebase --delete-branch`\n"
                "  • then `git -C ~/dotfiles pull --ff-only` (or let the hourly "
                "origin-parity healer do it)\n"
                "Already committed here by mistake? `git -C ~/dotfiles push origin "
                "main:<fix/name>`, open the PR from that branch, and after it merges "
                "`git -C ~/dotfiles reset --keep origin/main`.\n"
                "Deliberate anyway? Prefix the command with CLAUDE_DOTFILES_MAIN_OK=1.")
            return
    if "merge" in cmd and "CLAUDE_RED_MERGE_OK=1" not in cmd:
        hit = _merge_block(cmd, ev.cwd)
        if hit:
            _merge_deny(_guarded_repo(), *hit); return

    if "push" in cmd and "CLAUDE_RED_MERGE_OK=1" not in cmd and _push_to_main(cmd, ev.cwd):
        hooklib.deny(
            "BLOCKED: a push straight onto main of " + _guarded_repo() + ". It skips the "
            "pull request and its gate (there is no branch protection to stop it).\n"
            "Instead: push a branch, `gh pr create`, `./bin/dotfiles gate`, then merge.\n"
            "Deliberate anyway? Prefix the command with CLAUDE_RED_MERGE_OK=1.")
        return

    if "push" in cmd and "CLAUDE_STALE_DOCS_OK=1" not in cmd:
        stale = _stale_docs(cmd, ev.cwd)
        if stale:
            hooklib.deny(
                "BLOCKED: pushing a dotfiles branch whose generated docs are stale ("
                + ", ".join(stale) + "). The gate will go red on it (2026-11-13: #44 did, was "
                "merged anyway, and the phone was paged).\n"
                "Instead, in this checkout: `./bin/dotfiles inventory`, `git add -A`, "
                "`./bin/dotfiles map`, `git add -A`, `./bin/dotfiles map --check`, commit, "
                "then push.\n"
                "Deliberate anyway? Prefix the command with CLAUDE_STALE_DOCS_OK=1.")
            return

    hooklib.passthrough()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        hooklib.passthrough()   # a guard must never break the session
