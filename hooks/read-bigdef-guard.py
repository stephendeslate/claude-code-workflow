#!/usr/bin/env python3
"""PreToolUse hook on Read: substitute a head + grep-nudge for an unbounded
Read of a huge dependency type-def (node_modules/**/*.d.ts).

Why: Read is ~64% of all output bytes (2026-06-22 audit); the worst offenders
are 150-190KB slices of dependency .d.ts files (e.g. lucide-react.d.ts) read in
full when a Grep for the symbol would do. Mirrors read-image-rewrite.py: a
PreToolUse `deny` with the substitute in permissionDecisionReason.

Fires ONLY when: tool==Read, path matches **/node_modules/**/*.d.ts, file >
BIGDEF_MIN_BYTES, NO offset/limit in the call, and CLAUDE_RAW_BIGDEF unset.
Fail-open: any error or non-match → exit 0 with no decision; Read proceeds.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib

BIGDEF_MIN_BYTES = int(os.environ.get("CLAUDE_BIGDEF_MIN_BYTES") or 80 * 1024)
HEAD_LINES = 100


def _is_dep_dts(path: str) -> bool:
    p = path.replace("\\", "/")
    return "/node_modules/" in p and p.endswith(".d.ts")


def main() -> int:
    ev = hooklib.read_event()
    if ev is None:
        return 0  # fail-open
    try:
        if ev.tool_name != "Read" or os.environ.get("CLAUDE_RAW_BIGDEF"):
            return 0
        fp = ev.file_path
        # an explicit offset/limit (ev.bounded) means the caller is already slicing
        if not _is_dep_dts(fp) or ev.bounded:
            return 0
        path = Path(fp)
        if not path.is_file():
            return 0
        size = path.stat().st_size
        if size < BIGDEF_MIN_BYTES:
            return 0
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        head = "\n".join(lines[:HEAD_LINES])
        hooklib.deny(
            f"[read-bigdef-guard] {path.name} is a dependency type-def "
            f"({size // 1024} KB, {len(lines)} lines). Reading it whole dumps a "
            f"large payload for little signal. Use `Grep` for the symbol you need "
            f"instead. First {HEAD_LINES} lines below; set CLAUDE_RAW_BIGDEF=1 to "
            f"read it raw.\n\n----- head -----\n{head}",
            log_detail=f"read-bigdef-guard:{path.name}", session_id=ev.session_id, cwd=ev.cwd)
        return 0
    except Exception:
        return 0  # fail-open


if __name__ == "__main__":
    sys.exit(main())
