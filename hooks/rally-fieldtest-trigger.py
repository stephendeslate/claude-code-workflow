#!/usr/bin/env python3
"""PostToolUse (async) hook: fire rally-fieldtest on a build/install so a two-phone
field test is captured "when exactly appropriate" — without the user remembering.

Deliberately DUMB: it only decides "did a build/install just happen?" and shells
`rally-fieldtest auto`. The real gate (change set touches rally AND >=2 paired
iPhones) lives in `rally-fieldtest auto`, so this hook never spuriously captures.
Async in settings.json, so it never blocks the build.

Env: RALLY_FIELDTEST_OFF=1 disables; RALLY_FIELDTEST_BIN overrides the CLI path
(tests point it at a stub). Fail-open.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib

# A build or on-device install just ran — the moment a field test becomes possible.
BUILD_SIGNATURES = ("eas build", "run:ios", "devicectl device install",
                    "xcodebuild ", "expo run:ios")


def _is_build_command(cmd: str) -> bool:
    c = (cmd or "").lower()
    return any(sig in c for sig in BUILD_SIGNATURES)


def _bin() -> str:
    override = os.environ.get("RALLY_FIELDTEST_BIN")
    if override:
        return override
    # prefer the symlinked ~/.local/bin, fall back to the dotfiles source
    for cand in (Path.home() / ".local" / "bin" / "rally-fieldtest",
                 Path(__file__).resolve().parent.parent / "bin" / "rally-fieldtest"):
        if cand.exists():
            return str(cand)
    return "rally-fieldtest"


def main() -> int:
    if os.environ.get("RALLY_FIELDTEST_OFF"):
        return 0
    ev = hooklib.read_event()
    if ev is None:
        return 0
    try:
        if ev.tool_name != "Bash" or not _is_build_command(ev.command):
            return 0
        cwd = ev.cwd or os.getcwd()
        # detached: the gate + capture run in the background; the hook returns now
        subprocess.Popen([_bin(), "auto"], cwd=cwd,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return 0
    except Exception:
        return 0  # fail-open


if __name__ == "__main__":
    sys.exit(main())
