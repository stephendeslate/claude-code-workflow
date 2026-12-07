#!/usr/bin/env python3
"""Stop hook: a steward session may not end its turn with open work it is not waiting on.

Owner, 2026-11-28, after the pocketplur steward listed four open items as "follow-ups" and went
to sleep with no blocker on any of them: "run a gate that ensures you do not simply stop when
there are remaining open items."

SCOPE: only sessions started by `pocketplur-steward` (env PP_AGENT_MODE=steward). Everything
else returns immediately. Fail-open, like every hook here: an unreadable board allows the stop.

THE RULE. Every TASKS item whose Owner names the steward and whose Status is `claimed` or
`in-progress` must carry a LIVE wait, on a line `- **Waiting on:** <wait>`:

  pid <n>              a process this session started that is still running (a gate, a build) —
                       a descendant of the session's claude process, never one of its ancestors
  question <key>       a key in steward.json asked of the owner and not yet answered
  until <ISO time>     a named future event (an agent run, a cron), at most 24 h out

An item with no wait, or whose wait has gone dead (the pid exited, the question was answered,
the time passed), blocks the stop and the reason names it. A wait is checked, never trusted:
"waiting on CI" in prose is not a wait. An item owned by an earlier steward session counts too,
because a rotation must not orphan the work. Its `pid` waits read DEAD to the successor (not
its descendant), as does a gate detached with setsid: the successor re-checks the gate's result
and writes its own wait. Finish it, write a live wait, or mark it `done`
or `blocked` (with what it is blocked on) before the turn may end.

LOOP SAFETY: the same unresolved set blocked 3 times in a row is let through once and logged to
~/.claude/anomalies.log, so a hook bug can cost a few turns but never a wedged session.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

TASKS = Path(os.environ.get(
    "PP_STEWARD_TASKS",
    str(Path.home() / ".claude/projects/-srv-dev-projects-products-pocketplur/TASKS.md")))
STATE = Path(os.environ.get("PP_STEWARD_STATE", str(Path.home() / ".local/state/pocketplur")))
ANOMALIES = Path.home() / ".claude/anomalies.log"
MAX_REPEAT_BLOCKS = 3
MAX_UNTIL = timedelta(hours=24)


def task_blocks(text: str) -> list[tuple[str, str]]:
    """`### TASK-…` headings and their bodies. PURE."""
    out, cur, body = [], None, []
    for line in text.splitlines():
        if line.startswith("### TASK-"):
            if cur:
                out.append((cur, "\n".join(body)))
            cur, body = line[4:].split(":", 1)[0].strip(), []
        elif cur is not None:
            if line.startswith("## ") or line.startswith("# "):
                out.append((cur, "\n".join(body)))
                cur, body = None, []
            else:
                body.append(line)
    if cur:
        out.append((cur, "\n".join(body)))
    return out


def field(body: str, name: str) -> str:
    m = re.search(rf"^- \*\*{re.escape(name)}:\*\*\s*(.*)$", body, re.M)
    return m.group(1).strip() if m else ""


def wait_is_live(wait: str, *, now: datetime, pid_alive, questions: dict) -> str | None:
    """None if live; otherwise why not. PURE (pid_alive and questions are injected)."""
    if not wait:
        return "no `Waiting on:` line"
    m = re.match(r"pid\s+(\d+)\b", wait)
    if m:
        return None if pid_alive(int(m.group(1))) else f"pid {m.group(1)} has exited"
    m = re.match(r"question\s+(\S+)", wait)
    if m:
        q = questions.get(m.group(1))
        if q is None:
            return f"question {m.group(1)} is not in steward.json"
        return None if not q.get("answeredAt") else f"question {m.group(1)} was answered"
    m = re.match(r"until\s+(\S+)", wait)
    if m:
        try:
            t = datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
        except ValueError:
            return f"`until {m.group(1)}` is not an ISO time"
        if t.tzinfo is None:
            return f"`until {m.group(1)}` has no timezone"
        if t <= now:
            return f"`until {m.group(1)}` has passed"
        if t - now > MAX_UNTIL:
            return f"`until {m.group(1)}` is more than 24 h out"
        return None
    return f"`{wait[:60]}` is not a checkable wait (pid <n> | question <key> | until <ISO>)"


def unresolved(text: str, *, now: datetime, pid_alive, questions: dict) -> list[str]:
    """Open steward items with no live wait, as `TASK-id: why`. PURE."""
    out = []
    for tid, body in task_blocks(text):
        status = field(body, "Status").split()[0].lower() if field(body, "Status") else ""
        if status not in ("claimed", "in-progress"):
            continue
        if "steward" not in field(body, "Owner").lower():
            continue
        why = wait_is_live(field(body, "Waiting on"), now=now, pid_alive=pid_alive, questions=questions)
        if why:
            out.append(f"{tid}: {why}")
    return out


def _parent(pid: int) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return int(stat.rsplit(")", 1)[1].split()[1])
    except Exception:
        return None


def _comm(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except Exception:
        return ""


def _ancestors(pid: int) -> list[int]:
    out, p = [], _parent(pid)
    while p and p not in out:
        out.append(p)
        p = _parent(p)
    return out


def _pid_alive(pid: int) -> bool:
    """A wait the SESSION started: alive, a descendant of this session's claude process, and
    not one of the hook's own ancestors (review L1: `pid 1`, the tmux server or the session's
    own claude process would otherwise be a permanent wait that switches the gate off)."""
    if not Path(f"/proc/{pid}").exists():
        return False
    mine = _ancestors(os.getpid())
    if pid in mine or pid == os.getpid():
        return False
    session = next((a for a in mine if _comm(a) == "claude"), None)
    return session is not None and session in _ancestors(pid)


def main() -> int:
    if os.environ.get("PP_AGENT_MODE") != "steward":
        return 0
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}
    try:
        text = TASKS.read_text()
    except OSError:
        return 0
    try:
        questions = json.loads((STATE / "steward.json").read_text()).get("keys", {})
    except Exception:
        questions = {}
    items = unresolved(text, now=datetime.now(timezone.utc), pid_alive=_pid_alive, questions=questions)
    counter = STATE / "steward-stop-blocks.json"
    if not items:
        counter.unlink(missing_ok=True)
        return 0
    key = "|".join(sorted(items))
    try:
        prev = json.loads(counter.read_text())
    except Exception:
        prev = {}
    n = prev.get("n", 0) + 1 if prev.get("key") == key else 1
    if n > MAX_REPEAT_BLOCKS:
        counter.unlink(missing_ok=True)
        with ANOMALIES.open("a") as f:
            f.write(f"{datetime.now(timezone.utc).isoformat()} steward-open-items: let a stop through after "
                    f"{MAX_REPEAT_BLOCKS} identical blocks ({payload.get('session_id', '?')}): {key}\n")
        return 0
    try:
        counter.write_text(json.dumps({"key": key, "n": n}))
    except OSError:
        return 0  # no counter, no escape: an unwritable state dir must not block every stop (review L3)
    reason = ("Open steward work with no live wait — continue it before ending the turn "
              "(owner, 2026-11-28: do not simply stop with open items):\n- " + "\n- ".join(items) +
              "\nFinish it, or record a checked wait on the item (`- **Waiting on:** pid <n> | question <key> | "
              "until <ISO>`), or mark it done/blocked with what it is blocked on.")
    print(json.dumps({"decision": "block", "reason": reason}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
