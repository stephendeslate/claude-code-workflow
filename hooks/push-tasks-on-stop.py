#!/usr/bin/env python3
"""
push-tasks-on-stop — Stop hook.

Closes the cross-machine handoff gap: session-start only ever *pulls* (when
stale ≥ CLAUDE_TASKS_AUTOSYNC_HOURS, default 4h), so local TASKS.md + memory
edits don't propagate *off* a machine until the next session somewhere goes
stale. This hook pushes local state to the other box when a session stops, so
the latest work is already waiting when you sit down at the other machine.

Design (deliberately minimal, mirrors the autosync philosophy):
  - Fire-and-forget: spawns `sync-tasks push` DETACHED and exits immediately.
    A Stop hook must not block the stop on a network rsync.
  - NEVER blocks: always exit 0. This is propagation, not a gate (that's
    before-done.py's job).
  - Rate-limited: the Stop hook fires on every turn-stop, not just session
    close. A dedicated attempt-marker collapses bursty stops into at most one
    push per CLAUDE_TASKS_PUSH_MIN_INTERVAL seconds (default 120).
  - Fail-open everywhere: missing sync-tasks (other machines / fresh clone),
    other box asleep, any exception → exit 0 silently. The other box being
    OFF is the normal case this is meant to handle, so a failed push is not
    an error to surface — session-start `both` remains the authoritative
    reconcile + failure-surfacing path.
  - Own log (`.tasks-push.log`): kept separate from `.tasks-autosync.log` so a
    routine "other box asleep" push failure can't be misread as an autosync
    failure by session-start's _detect_prior_sync_failure.

Disable with CLAUDE_TASKS_PUSH_ON_STOP=0.
"""
from __future__ import annotations

import datetime
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

PUSH_ENABLED = os.environ.get("CLAUDE_TASKS_PUSH_ON_STOP", "1") != "0"
MIN_INTERVAL_S = float(os.environ.get("CLAUDE_TASKS_PUSH_MIN_INTERVAL", "120"))


def main() -> int:
    # Read + discard the Stop hook's stdin JSON; we never act on it.
    try:
        sys.stdin.read()
    except Exception:
        pass

    if not PUSH_ENABLED:
        return 0

    sync_tasks = shutil.which("sync-tasks") or str(
        Path.home() / ".local" / "bin" / "sync-tasks"
    )
    if not Path(sync_tasks).is_file():
        return 0  # not a multi-machine box / fresh clone — nothing to do

    attempt_marker = Path.home() / ".claude" / ".tasks-last-push-attempt"

    # Rate-limit: skip if we attempted a push within the interval. Gating on
    # ATTEMPT (not success) means a down peer won't make us retry every turn.
    try:
        if attempt_marker.is_file():
            age_s = time.time() - attempt_marker.stat().st_mtime
            if age_s < MIN_INTERVAL_S:
                return 0
    except Exception:
        pass  # unreadable marker → fall through and attempt (still fail-open)

    # Stamp the attempt BEFORE spawning so rapid concurrent stops don't pile up.
    try:
        attempt_marker.write_text(
            datetime.datetime.now().astimezone().isoformat() + "\n"
        )
    except Exception:
        pass

    log_path = Path.home() / ".claude" / ".tasks-push.log"
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import hooklib
        hooklib.rotate_if_over(log_path, 1024 * 1024)
    except Exception:
        pass
    try:
        logf = open(log_path, "a")
        logf.write(
            f"\n--- {datetime.datetime.now().isoformat()} stop-hook push ---\n"
        )
        logf.flush()
        subprocess.Popen(
            # --no-marker: propagate OUT without refreshing .tasks-last-synced,
            # so an outbound stop-push can't suppress the next session's
            # inbound auto-pull (see sync-tasks header).
            [sync_tasks, "push", "--no-marker"],
            stdout=logf,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # detach: survives hook return
        )
    except Exception:
        pass  # fail-open: a failed push must never block the stop

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # Absolute backstop — a Stop hook must never block on its own bug.
        sys.exit(0)
