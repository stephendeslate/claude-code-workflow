#!/usr/bin/env python3
"""PostToolUse (asyncRewake) hook: pull TestFlight device health after a build/submit
so it enters the loop deterministically — the fix for the Expo device-health MCP
firing 0 times in 14 days (gated on the model remembering).

On an `eas build` / `eas submit`, runs asc-build-health for the app and:
  - writes the summary to ~/.claude/.asc-health/<app>.md (durable backstop), and
  - prints it to stderr + exits 2 so, configured as asyncRewake, Claude is woken
    with the health summary as a system-reminder.
Rate-limited per session so multiple eas commands don't re-pull.

Env: ASC_HEALTH_OFF=1 disables; ASC_HEALTH_BIN overrides the CLI (tests);
ASC_HEALTH_MIN_INTERVAL seconds (default 300). Fail-open: any error → exit 0.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib

BUILD_SIGNATURES = ("eas build", "eas submit")
MIN_INTERVAL = int(os.environ.get("ASC_HEALTH_MIN_INTERVAL") or 300)


def _is_build_command(cmd: str) -> bool:
    c = (cmd or "").lower()
    return any(sig in c for sig in BUILD_SIGNATURES)


def _bin() -> str:
    override = os.environ.get("ASC_HEALTH_BIN")
    if override:
        return override
    for cand in (Path.home() / ".local" / "bin" / "asc-build-health",
                 Path(__file__).resolve().parent.parent / "bin" / "asc-build-health"):
        if cand.exists():
            return str(cand)
    return "asc-build-health"


def _state_dir() -> Path:
    return Path(os.environ.get("ASC_HEALTH_STATE") or (Path.home() / ".claude" / ".asc-health"))


def _marker(session: str) -> Path:
    return _state_dir() / f".ratelimit-{session or 'no-session'}"


def _recently_surfaced(session: str) -> bool:
    """True if we surfaced health for this session within MIN_INTERVAL. Read-only —
    the marker is written only AFTER a summary is actually produced (see _mark_surfaced),
    so a premature/empty pull (build not on ASC yet) doesn't suppress a later retry."""
    try:
        return int(time.time()) - int(_marker(session).read_text().strip()) < MIN_INTERVAL
    except Exception:
        return False


def _mark_surfaced(session: str) -> None:
    p = _marker(session)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(int(time.time())))
    except OSError:
        pass


_CD_PATTERNS = (
    r'cd\s+"([^"]+)"\s*&&',      # cd "path with spaces" &&
    r"cd\s+'([^']+)'\s*&&",      # cd 'path with spaces' &&
    r"cd\s+([^\"'&|;]+?)\s*&&",  # cd /bare/path &&
)


def _project_dir(command: str, fallback: str) -> str:
    """Resolve the dir the BUILD targets, not merely the session's cwd.

    Same bug class as eas-build-version-guard.sh carried from 2026-06-25 to
    2026-08-17: it resolved from the session cwd, so in a worktree session it
    reported on a DIFFERENT worktree's app.json than the build used. Measured
    that day — it announced "build 278" throughout a build 293 run, because the
    session sat in one worktree while the build ran in another.

    A leading `cd <dir> &&` in the command is what actually says where the build
    happened, so it wins. NOTE the guard's original fix attempt used a `\\1`
    backreference, which bash ERE does not support (it matches a literal "1")
    and therefore never fired; in Python `re` a backreference WOULD work, but
    three explicit alternatives are used here anyway so the two implementations
    read the same way.
    """
    import re as _re

    for pat in _CD_PATTERNS:
        m = _re.search(pat, command or "")
        if m:
            cand = m.group(1).strip()
            if cand and os.path.isdir(cand):
                return cand
    return fallback


def main() -> int:
    if os.environ.get("ASC_HEALTH_OFF"):
        return 0
    ev = hooklib.read_event()
    if ev is None:
        return 0
    try:
        if ev.tool_name != "Bash" or not _is_build_command(ev.command):
            return 0
        if _recently_surfaced(ev.session_id):
            return 0
        cwd = _project_dir(ev.command, ev.cwd or os.getcwd())
        r = subprocess.run([_bin(), "--json"], cwd=cwd, capture_output=True,
                           text=True, timeout=30)
        out = (r.stdout or "").strip()
        if not out:
            return 0
        try:
            h = json.loads(out)
        except Exception:
            return 0
        summary = (f"TestFlight health for {h.get('app')} build {h.get('build')}: "
                   f"state={h.get('processingState')}, installs={h.get('installCount')}, "
                   f"crashes={h.get('crashCount')}, feedback={h.get('feedbackCount')}, "
                   f"sessions={h.get('sessionCount')}.")
        # durable backstop
        try:
            d = _state_dir()
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{h.get('app')}.md").write_text(summary + "\n")
        except OSError:
            pass
        # rate-limit ONLY now that a real summary was produced (finding #2)
        _mark_surfaced(ev.session_id)
        # surface to Claude (asyncRewake: exit 2 + stderr shown as a system-reminder)
        print(summary, file=sys.stderr)
        return 2
    except Exception:
        return 0  # fail-open


if __name__ == "__main__":
    sys.exit(main())
