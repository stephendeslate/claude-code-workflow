#!/usr/bin/env python3
"""PostCompact + SessionStart(compact) hook: re-inject the pre-compaction snapshot.

Reads the sidecar precompact-snapshot wrote and feeds it back as additionalContext
so the freshly-compacted window still knows the active TASKS claim, branch, and
build number. Consumes (deletes) the sidecar after emitting so PostCompact and the
SessionStart(compact) backstop don't double-inject. Fail-open (no sidecar → silent).

Escape: CLAUDE_COMPACT_SNAPSHOT_OFF=1. Sidecar dir: CLAUDE_COMPACT_SNAPSHOT_DIR.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib


def _snap_dir() -> Path:
    base = os.environ.get("CLAUDE_COMPACT_SNAPSHOT_DIR")
    return Path(base) if base else (Path.home() / ".claude" / ".compact-snapshot")


def clear_recall_marker(session_id: str) -> None:
    """After a compaction the recalled facts are gone from the window, so the
    memory-recall once-per-session marker must reset (audit A2). Fail-open."""
    if not session_id:
        return
    try:
        base = os.environ.get("MEMORY_RECALL_SEEN_DIR")
        d = Path(base) if base else (Path.home() / ".claude" / ".memory-recall-seen")
        (d / f"{session_id}.json").unlink(missing_ok=True)
    except Exception:
        pass


def main() -> int:
    ev = hooklib.read_event()
    try:
        clear_recall_marker(str(ev.get("session_id") or ""))
    except Exception:
        pass
    if os.environ.get("CLAUDE_COMPACT_SNAPSHOT_OFF"):
        return 0
    if ev is None:
        return 0
    try:
        sid = ev.session_id or "no-session"
        sidecar = _snap_dir() / f"{sid}.md"
        if not sidecar.is_file():
            return 0
        text = sidecar.read_text(encoding="utf-8", errors="replace").strip()
        # consume first so a crash mid-emit can't cause a re-inject loop
        try:
            sidecar.unlink()
        except OSError:
            pass
        if text:
            event_name = ev.get("hook_event_name") or "PostCompact"
            hooklib.add_context(
                "State carried across the last context compaction — do not re-derive:\n"
                + text, event_name)
        return 0
    except Exception:
        return 0  # fail-open


if __name__ == "__main__":
    sys.exit(main())
