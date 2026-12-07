#!/usr/bin/env python3
"""PreToolUse hook on Read: substitute a head + grep-nudge for an unbounded Read
of a large FIRST-PARTY source file.

Why: the read-guards already cover dependency type-defs (read-bigdef-guard) and
generated build artifacts (read-build-artifact-guard), but NOT oversized project
source. The pocketplur audit found `mesh-coordinator.ts` at 153 KB read at
245-613 KB and full-file-edited 20+ times in one session (~3 MB of edit output on
one file). Reading a 150 KB source file whole dumps a large payload when a Grep
for the symbol, or an offset/limit slice, would do — and the size is itself a
code smell (see the companion edit-file-girth-nudge).

Fires ONLY when: tool==Read, path is first-party SOURCE (a source extension, NOT
under node_modules / a build dir, NOT a .d.ts), file > BIGSOURCE_MIN_BYTES, NO
offset/limit, and CLAUDE_RAW_BIGSOURCE unset. Fail-open: any error or non-match →
exit 0 with no decision; the Read proceeds.

Escape: CLAUDE_RAW_BIGSOURCE=1 (read raw). Threshold: CLAUDE_BIGSOURCE_MIN_BYTES.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib

BIGSOURCE_MIN_BYTES = int(os.environ.get("CLAUDE_BIGSOURCE_MIN_BYTES") or 80 * 1024)
HEAD_LINES = 120

# First-party source we might over-read. Kept deliberately common-language.
SRC_EXT = (".ts", ".tsx", ".js", ".jsx", ".py", ".swift", ".kt", ".go", ".rs", ".sql")
# Owned by other guards / not first-party: dependency trees + generated build output.
EXCLUDE_DIRS = ("/node_modules/", "/.next/", "/ios/build/", "/android/build/",
                "/deriveddata/", "/build/build/", "/.expo/", "/dist/")


def _is_bigsource_candidate(path: str) -> bool:
    p = path.replace("\\", "/").lower()
    if any(x in p for x in EXCLUDE_DIRS):
        return False
    if p.endswith(".d.ts"):          # declaration files → read-bigdef-guard's turf
        return False
    return p.endswith(SRC_EXT)


def main() -> int:
    ev = hooklib.read_event()
    if ev is None:
        return 0  # fail-open
    try:
        if ev.tool_name != "Read" or os.environ.get("CLAUDE_RAW_BIGSOURCE"):
            return 0
        fp = ev.file_path
        # an explicit offset/limit means the caller is already slicing on purpose
        if not _is_bigsource_candidate(fp) or ev.bounded:
            return 0
        path = Path(fp)
        if not path.is_file():
            return 0
        size = path.stat().st_size
        if size < BIGSOURCE_MIN_BYTES:
            return 0
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        head = "\n".join(lines[:HEAD_LINES])
        hooklib.deny(
            f"[read-bigsource-guard] {path.name} is a large source file "
            f"({size // 1024} KB, {len(lines)} lines). Reading it whole dumps a "
            f"large payload and rots context. Use `Grep` for the symbol you need, "
            f"or Read a slice with offset/limit. A file this big is also a split "
            f"candidate. First {HEAD_LINES} lines below; set CLAUDE_RAW_BIGSOURCE=1 "
            f"to read it raw.\n\n----- head -----\n{head}",
            log_detail=f"read-bigsource-guard:{path.name}", session_id=ev.session_id, cwd=ev.cwd)
        return 0
    except Exception:
        return 0  # fail-open


if __name__ == "__main__":
    sys.exit(main())
