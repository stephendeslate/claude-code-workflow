#!/usr/bin/env python3
"""Block a bare `git stash` op in a repo whose stash stack is SHARED.

WHY THIS IS A HOOK AND NOT A RULE. The rule already existed, in the user-level
CLAUDE.md, in these words: "Never use bare `git stash` / `git stash pop` — you
could pop another session's changes." It was not followed, and the cost was
real: pocketplur carried `stash@{1}`, created 2026-07-17, whose ENTIRE content
was five deletions —

    D RPC_CONTRACT.md  D SCHEMA_CONTRACT.md  D SCHEMA_CONTRACT_CHANGELOG.md
    D SUBMISSION_RUNBOOK.md  D pnpm-lock.yaml        (21,260 deletions, 0 insertions)

— against a repo with SIX worktrees sharing one stack. Every one of those files
is current on main, so applying it is never correct; it is a booby trap, not
work. It went off at least four times: three in one session's `ingest` worktree
(each time also stripping node_modules, costing a reinstall and a re-run of the
gate) and once in `mobile-build`, which was still sitting broken when this was
written. `git stash apply` does not consume the entry, which is why it recurred.

This is the `lq` lesson from the same CLAUDE.md, applied: a rule gated on the
model remembering it trends to zero adoption. Wire it or it dies.

SCOPE — deliberately narrow, because a guard that cries wolf gets switched off:
  * fires ONLY when the repo actually has >1 worktree. A single checkout owns
    its stack and `git stash pop` there is ordinary, correct git.
  * ALLOWS every read (`list`/`show`), an explicit `push -m <tag>` (the
    sanctioned way to set work aside), `apply`/`pop` by explicit SHA (the
    sanctioned way to get it back), and `drop`/`branch` by explicit ref.
  * BLOCKS the ambiguous forms that resolve to `stash@{0}` — whoever's that is.

Escape: CLAUDE_STASH_OK=1 in the command, for a deliberate cross-worktree apply.
Fail-open on anything unexpected: this must never block real work.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib  # noqa: E402

# `git stash ...` with optional leading env assignments / path prefix.
_STASH_RE = re.compile(r"(?:^|[;&|]\s*|\s)git\s+(?:-[^\s]+\s+)*stash\b(?P<rest>[^;&|]*)", re.I)
# A 7-40 char hex ref names ONE specific entry — the sanctioned recovery form.
_EXPLICIT_SHA = re.compile(r"\b[0-9a-f]{7,40}\b", re.I)
# Subcommands that never mutate anyone else's work.
_READ_ONLY = ("list", "show")


def _worktree_count(cwd: str) -> int:
    """How many worktrees share this repo's stash stack. 1 (or 0 on error) is safe."""
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=cwd or None, capture_output=True, text=True, timeout=5,
        )
        if common.returncode != 0:
            return 0
        d = Path((cwd or ".")) / common.stdout.strip() if not common.stdout.strip().startswith("/") \
            else Path(common.stdout.strip())
        wt = d / "worktrees"
        # The primary checkout plus one dir per linked worktree.
        return 1 + (len([p for p in wt.iterdir() if p.is_dir()]) if wt.is_dir() else 0)
    except Exception:
        return 0


def main() -> None:
    ev = hooklib.read_event()
    if ev is None or ev.tool_name != "Bash":
        hooklib.passthrough(); return
    cmd = ev.command
    if not cmd or "stash" not in cmd:
        hooklib.passthrough(); return
    if "CLAUDE_STASH_OK=1" in cmd:
        hooklib.passthrough(); return

    m = _STASH_RE.search(cmd)
    if not m:
        hooklib.passthrough(); return
    rest = (m.group("rest") or "").strip()
    first = rest.split()[0] if rest.split() else ""

    if first in _READ_ONLY:
        hooklib.passthrough(); return
    # Any form naming ONE entry by hex sha is explicit about what it touches.
    if _EXPLICIT_SHA.search(rest):
        hooklib.passthrough(); return
    # `push`/`save` carrying a message is the sanctioned way to set work aside:
    # the tag is what lets the owner find their own entry again later.
    if first in ("push", "save") and re.search(r"(^|\s)(-m|--message)(\s|=)", rest):
        hooklib.passthrough(); return

    if _worktree_count(ev.cwd) <= 1:
        hooklib.passthrough(); return   # sole owner of the stack — ordinary git

    hooklib.deny(
        f"BLOCKED: `git stash {first or '(bare)'}` in a repo with "
        f"{_worktree_count(ev.cwd)} worktrees — they SHARE one stash stack, so this "
        "resolves to stash@{0}, which may be another session's work (or a trap: "
        "pocketplur carried a stash whose whole content was 5 file DELETIONS, and "
        "it went off 4 times).\n"
        "Instead:\n"
        "  • set work aside → a temporary WIP commit, or "
        "`git stash push -u -m \"<unique-tag>\"`\n"
        "  • get it back → `git stash list --format='%H %gs'`, then "
        "`git stash apply <sha>` (never a bare pop)\n"
        "  • inspect first → `git stash show -p <sha>`\n"
        "Deliberate anyway? Prefix the command with CLAUDE_STASH_OK=1."
    )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        hooklib.passthrough()   # a guard must never break the session
