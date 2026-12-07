#!/usr/bin/env python3
"""PostToolUse hook on Edit/Write/MultiEdit: NON-BLOCKING nudge when the edited
source file is large enough to be a split candidate.

Why: the pocketplur audit found `mesh-coordinator.ts` grown to 153 KB / thousands
of lines, edited full-file 20+ times in one session. A file that big rots context
and makes edits less reliable (see the companion read-bigsource-guard for the read
side). This is the WRITE-side counterpart: after an edit lands, if the file crosses
a split threshold, emit a one-line stderr nudge — never a block.

Always exits 0 (observability, never enforcement). Debounced per (session, file)
so it fires once per file per session. Fail-open.

Escape: CLAUDE_EDIT_SPLIT_OFF=1. Threshold: CLAUDE_EDIT_SPLIT_LINES (default 1500).
State dir: CLAUDE_EDIT_GIRTH_STATE (default ~/.claude/.edit-girth).
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib

SRC_EXT = (".ts", ".tsx", ".js", ".jsx", ".py", ".swift", ".kt", ".go", ".rs", ".sql")
SPLIT_LINES = int(os.environ.get("CLAUDE_EDIT_SPLIT_LINES") or 1500)


def _state_dir(session: str) -> Path:
    base = os.environ.get("CLAUDE_EDIT_GIRTH_STATE")
    root = Path(base) if base else (Path.home() / ".claude" / ".edit-girth")
    return root / (session or "no-session")


def main() -> int:
    ev = hooklib.read_event()
    if ev is None or os.environ.get("CLAUDE_EDIT_SPLIT_OFF"):
        return 0
    try:
        fp = ev.file_path
        if not fp.lower().endswith(SRC_EXT):
            return 0
        path = Path(fp)
        if not path.is_file():
            return 0
        # count lines cheaply
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            n = sum(1 for _ in fh)
        if n <= SPLIT_LINES:
            return 0
        # debounce once per (session, file)
        marker = _state_dir(ev.session_id) / hashlib.sha1(
            str(path).encode("utf-8", "ignore")).hexdigest()
        if marker.exists():
            return 0
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(str(n))
        except OSError:
            pass
        # Surface to the MODEL (Claude is the actor doing the oversized edits), not
        # just the user. A PostToolUse exit-0 stderr line is user-transcript-only and
        # never reaches Claude's context; additionalContext does. Debounced above so
        # this fires once per (session, file).
        hooklib.add_context(
            f"Note: {path.name} is now {n} lines. Large source files rot context and "
            f"make edits less reliable — consider splitting it into focused modules.",
            "PostToolUse")
        return 0
    except Exception:
        return 0  # fail-open


if __name__ == "__main__":
    sys.exit(main())
