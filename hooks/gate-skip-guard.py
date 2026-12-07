#!/usr/bin/env python3
"""A gate may be skipped — but only after the skip has been ESCALATED.

WHY. Every verification gate in this workflow ships an escape hatch, and each
is a bare env var: set it to 1 and the gate goes quiet, leaving nothing behind
that says who skipped it, why, or whether the failure was even theirs.

The failure mode is not the first skip, it is the SECOND. On 2026-09-03 a
session ran `CLAUDE_MIGRATION_LEDGER_SKIP=1` twice in one day because
`check:migration-ledger` was red for another session's unpushed migrations. The
skip was defensible both times and the drift was real and NOT that session's
fault — but nothing forced it to establish that, and nothing recorded the
finding. Only on being challenged did anyone check whether prod was actually
consistent (it was) or whether the owning session knew (it did not: the
migration files sat in four unpushed commits, so no remote described a table
that was live in production). Owner, that day: "a skip that becomes routine is
how the next real drift gets waved through."

THE RULE THIS ENFORCES. A skip must name an escalation artifact, and the
artifact must already EXIST. That is "verify and escalate" made
machine-checkable: you cannot suppress a gate you have not filed against, and
filing requires having looked.

    ✗  CLAUDE_MIGRATION_LEDGER_SKIP=1 pnpm check:migration-ledger
    ✓  CLAUDE_SKIP_REASON=TASK-relay-mule-migrations-unpushed \
       CLAUDE_MIGRATION_LEDGER_SKIP=1 pnpm check:migration-ledger

A COMPANION VARIABLE, not the skip's own value, deliberately: two of the gates
compare `=== "1"` exactly (scripts/icm/check.mjs,
scripts/supabase/check-migration-ledger.mjs), so folding a reason into the value
would silently stop skipping and turn this guard into a way to fail a gate you
meant to bypass. The consumers are untouched.

IT CANNOT BE STEPPED AROUND BY EXPORTING. Claude Code gives each Bash call a
fresh shell — env assignments do not persist between calls — so a gate skip has
to ride inline on the command that needs it, which is exactly what this reads.

SCOPE is an explicit allowlist of VERIFICATION suppressions. The many other
`CLAUDE_*` toggles (raw images, lfetch bypass, search bypass) change how a tool
reads, not whether a check ran, and are none of this guard's business. A guard
that fires on everything gets switched off.

Escape: CLAUDE_SKIP_REASON=unfiled-<why> is REFUSED on purpose. If the artifact
does not exist yet, file it — that is the whole point. For a genuine emergency
the honest move is to fix or accept the gate, not to route around the record.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib  # noqa: E402

# VERIFICATION suppressions only — each of these makes a check stop reporting.
GATE_SKIPS = (
    "CLAUDE_MIGRATION_LEDGER_SKIP",
    "CLAUDE_PRODUCTION_GATE_SKIP",
    "CLAUDE_REVIEW_SKIP",
    "CLAUDE_ICM_SKIP",
)
# NOT here, deliberately: CLAUDE_EAS_CLOUD_OK and CLAUDE_STASH_OK. Those are
# ACTION overrides (spend money; touch a shared stash), each already denied by
# its own guard with its own reasoning. This guard is about suppressing a CHECK
# — the thing that leaves no trace and gets easier every time it is done.
_FALSEY = {"", "0", "false", "no"}
_REASON_RE = re.compile(r"\bCLAUDE_SKIP_REASON=(?P<v>[^\s;&|]+)")
# The repo's own escalation unit. Greppable, so its existence is checkable.
_SEGMENT_RE = re.compile(r"(?:&&|\|\||[;\n|])")
_TASK_RE = re.compile(r"^TASK-[A-Za-z0-9][A-Za-z0-9._-]*$")


_HEREDOC_RE = re.compile(r"<<-?\s*[\"\']?(\w+)[\"\']?.*?^\s*\1\s*$", re.S | re.M)
_SQ_RE = re.compile(r"'[^']*'")
_DQ_RE = re.compile(r'"[^"]*"')


def _executable_part(cmd: str) -> str:
    """What the SHELL would run, with inert text removed.

    A heredoc body is DATA — a commit message, a file being written, a doc that
    quotes the rule. Scanning it made this guard block the commit that shipped
    it. Quoted strings go for the same reason: an env assignment cannot be
    quoted and still take effect, so anything inside quotes is prose about a
    skip, never a skip.
    """
    out = _HEREDOC_RE.sub(" ", cmd)
    out = _SQ_RE.sub(" ", out)
    out = _DQ_RE.sub(" ", out)
    return out

def _skips_in(cmd: str) -> list[str]:
    out = []
    for name in GATE_SKIPS:
        m = re.search(rf"\b{name}=(?P<v>[^\s;&|]*)", cmd)
        if m and m.group("v").strip().strip("\"'").lower() not in _FALSEY:
            out.append(name)
    return out


def _task_exists(task_id: str) -> bool:
    """True when some TASKS board already carries this id.

    Searched across every project board rather than resolved from cwd: a
    worktree's slug is not the project's slug, and a guard that cannot find a
    board it should have found would block correct work.
    """
    root = Path.home() / ".claude" / "projects"
    try:
        for board in root.glob("*/TASKS.md"):
            try:
                if task_id in board.read_text(errors="ignore"):
                    return True
            except OSError:
                continue
    except Exception:
        return True   # cannot look ⇒ do not block
    return False


def main() -> None:
    ev = hooklib.read_event()
    if ev is None or ev.tool_name != "Bash":
        hooklib.passthrough(); return
    cmd = _executable_part(ev.command or "")
    if not cmd or "CLAUDE_" not in cmd:
        hooklib.passthrough(); return

    # EVERY segment, not the first one that happens to carry a skip.
    #
    # A compound command runs several commands, each with its OWN inline env.
    # Scanning the whole string let a filed reason on the first command satisfy
    # an unrelated skip on a later one. The first fix was no better: it checked
    # the first segment CONTAINING a skip, which in the very chain that exposed
    # the hole was the valid one, so the offending segment was never read. Both
    # were found by running the real chain against the live guard, which is the
    # only thing that would have shown it — the unit tests passed at each step.
    for seg in _SEGMENT_RE.split(cmd):
        skips = _skips_in(seg)
        if not skips:
            continue
        named = ", ".join(skips)
        m = _REASON_RE.search(seg)
        if not m:
            hooklib.deny(
                f"BLOCKED: {named} with no CLAUDE_SKIP_REASON.\n"
                "A gate may be skipped, but the skip has to be ESCALATED first — otherwise "
                "nothing records who suppressed a check, why, or whether the failure was even "
                "theirs. The second skip is the dangerous one: it is how a real drift gets "
                "waved through.\n"
                "Do this instead:\n"
                "  1. VERIFY the failure is not yours (read what the gate actually says; "
                "check the live system, not the source).\n"
                "  2. ESCALATE it — add a `### TASK-<id>` entry to the project's TASKS.md "
                "with what you verified and the ask for whoever owns it.\n"
                f"  3. Re-run with:  CLAUDE_SKIP_REASON=TASK-<id> {skips[0]}=1 <command>\n"
                "If the gate is failing on YOUR change, fix the change."
            )
            return
        reason = m.group("v").strip().strip("\"'")
        if not _TASK_RE.match(reason):
            hooklib.deny(
                f"BLOCKED: CLAUDE_SKIP_REASON={reason!r} is not a TASK id.\n"
                "It must name a filed escalation — `TASK-<id>` — so the skip points at a "
                "record someone else can pick up. Prose is not an artifact."
            )
            return
        if not _task_exists(reason):
            hooklib.deny(
                f"BLOCKED: {reason} is not on any TASKS board.\n"
                f"File it FIRST — that is the point of the rule. Add a `### {reason}` entry "
                "with what you verified about the failure and the ask for whoever owns it, "
                "then re-run this command unchanged."
            )
            return

    hooklib.passthrough()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        hooklib.passthrough()   # a guard must never break the session
