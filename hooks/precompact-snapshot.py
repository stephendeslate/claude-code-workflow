#!/usr/bin/env python3
"""PreCompact hook: snapshot load-bearing state before Claude Code compacts.

Claude Code already auto-compacts when the window fills; compaction is lossy. This
writes the active TASKS claim + current branch + build number to a per-session
sidecar so postcompact-restore can re-inject it afterward. Best-effort; never
blocks (PreCompact output is advisory). Fail-open.

Escape: CLAUDE_COMPACT_SNAPSHOT_OFF=1. Sidecar dir: CLAUDE_COMPACT_SNAPSHOT_DIR
(default ~/.claude/.compact-snapshot).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hooklib
sys.path.insert(0, str(HERE.parent / "lib"))


def _snap_dir() -> Path:
    base = os.environ.get("CLAUDE_COMPACT_SNAPSHOT_DIR")
    return Path(base) if base else (Path.home() / ".claude" / ".compact-snapshot")


def main() -> int:
    if os.environ.get("CLAUDE_COMPACT_SNAPSHOT_OFF"):
        return 0
    ev = hooklib.read_event()
    if ev is None:
        return 0
    try:
        import compact_snapshot_lib as csl
        cwd = ev.cwd or os.getcwd()
        sid = ev.session_id or "no-session"
        snapshot = csl.build_snapshot(cwd, sid)
        if not snapshot.strip():
            return 0  # nothing worth carrying across the compaction
        d = _snap_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sid}.md").write_text(snapshot, encoding="utf-8")
        return 0
    except Exception:
        return 0  # fail-open


if __name__ == "__main__":
    sys.exit(main())
