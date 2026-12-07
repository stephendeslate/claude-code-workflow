#!/usr/bin/env python3
"""PreToolUse hook on Read: block an unbounded Read of a generated build
artifact (Next.js `.next` chunks, Xcode/RN `ios/build` output, android build,
DerivedData). These are compiled/minified outputs with zero source-level signal
— a single `.next` webpack chunk runs 300KB-1MB and an Xcode build manifest can
hit tens of MB (2026-07-02 audit: 34.6 MB/7d of >=80KB reads in one project, the
worst offenders being build chunks). Mirrors read-bigdef-guard: a PreToolUse
`deny` with a read-the-source nudge in permissionDecisionReason.

Fires ONLY when: tool==Read, path under a build-output dir, file >
BUILDGUARD_MIN_BYTES, NO offset/limit in the call, and CLAUDE_RAW_BUILD unset.
Fail-open: any error or non-match → exit 0 with no decision; the Read proceeds.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib

MIN_BYTES = int(os.environ.get("CLAUDE_BUILDGUARD_MIN_BYTES") or 50 * 1024)

# path substrings marking a generated build-output tree (never project source)
_BUILD_MARKERS = ("/.next/", "/ios/build/", "/android/build/",
                  "/android/app/build/", "/DerivedData/", "/build/Build/")


def _is_build_artifact(path: str) -> bool:
    p = path.replace("\\", "/")
    return any(m in p for m in _BUILD_MARKERS)


def main() -> int:
    ev = hooklib.read_event()
    if ev is None:
        return 0  # fail-open
    try:
        if ev.tool_name != "Read" or os.environ.get("CLAUDE_RAW_BUILD"):
            return 0
        fp = ev.file_path
        # an explicit offset/limit (ev.bounded) means the caller is already slicing
        if not _is_build_artifact(fp) or ev.bounded:
            return 0
        path = Path(fp)
        if not path.is_file():
            return 0
        size = path.stat().st_size
        if size < MIN_BYTES:
            return 0
        hooklib.deny(
            f"[read-build-artifact-guard] {path.name} is a generated build "
            f"artifact ({size // 1024} KB, under a build-output dir). Compiled/"
            f"minified output carries no source-level signal — read the ORIGINAL "
            f"source (under src/, app/, etc.) or Grep for the symbol instead. "
            f"Set CLAUDE_RAW_BUILD=1 to read it raw.",
            log_detail=f"read-build-artifact-guard:{path.name}", session_id=ev.session_id, cwd=ev.cwd)
        return 0
    except Exception:
        return 0  # fail-open


if __name__ == "__main__":
    sys.exit(main())
