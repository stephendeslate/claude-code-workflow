#!/usr/bin/env python3
"""
wrong-machine — PreToolUse(Bash) hook.

Blocks a Bash invocation when the command requires a platform the
current machine doesn't have. Surfaces the right SSH target in the
deny message so the assistant can retry on the right box.

Caught on Linux (evo-x2):
  - xcrun / xcodebuild / simctl / fastlane (iOS toolchain)
  - pod install/update/repo/init (CocoaPods)

Caught on Mac (macbook-pro):
  - rocm-smi / radeontop (raw AMD GPU tooling — no forwarding shim)

Note: ltranscribe / lvideo-frames / lstitch are NOT blocked on the Mac —
the ~/.local/bin/ltool-forward shim forwards them to EVO (and lstitch runs
locally), so they work as plain commands here. See ltool-layer memory.

Disable per session: CLAUDE_WRONG_MACHINE_BYPASS=1

Exit codes:
  0 — allow
  2 — block (stderr goes back to the assistant)
"""
from __future__ import annotations

import os
import shlex
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hooklib

# Best-effort telemetry of blocks (PreToolUse denials never reach the
# PostToolUse logger). Never let it break the hook.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import usage_log
except Exception:  # pragma: no cover
    usage_log = None

MAC_ONLY = {"xcrun", "xcodebuild", "simctl", "fastlane"}
MAC_ONLY_PREFIXES = ("pod install", "pod update", "pod repo", "pod init")

# Raw GPU diagnostics that have no forwarding shim. The l* media tools
# (ltranscribe/lvideo-frames/lstitch) are intentionally NOT here — the
# ltool-forward shim makes them work from the Mac.
STRIX_ONLY = {"rocm-smi", "radeontop"}

# (other-host, other-user) per current platform.
OTHER_MACHINE = {
    "linux": ("macbook-pro", "stephendeslate"),
    "darwin": ("evo-x2", "dev"),
}


def detect_platform() -> str:
    h = socket.gethostname().lower()
    if "macbook" in h or "darwin" in h:
        return "darwin"
    if h.startswith("evo-x2") or h == "evo-x2":
        return "linux"
    # Fallback: uname-ish
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("linux"):
        # On generic Linux that isn't the Strix box, the Strix-only
        # commands won't be installed anyway, so blocking is fine.
        return "linux"
    return "unknown"


def check(cmd: str, platform: str) -> str | None:
    s = cmd.strip()
    if not s:
        return None
    try:
        tokens = shlex.split(s)
    except Exception:
        return None
    if not tokens:
        return None
    first = tokens[0]

    if platform == "linux":
        if first in MAC_ONLY:
            return (
                f"`{first}` requires the iOS toolchain (Xcode / CoreSimulator), "
                f"which isn't on evo-x2."
            )
        for prefix in MAC_ONLY_PREFIXES:
            if s.startswith(prefix):
                return (
                    f"`{prefix}` is a CocoaPods invocation — only the Mac has "
                    f"the iOS toolchain."
                )
    elif platform == "darwin":
        if first in STRIX_ONLY:
            return (
                f"`{first}` requires the Strix Halo + ROCm + Ollama stack — "
                f"only on evo-x2."
            )
    return None


def main() -> int:
    if os.environ.get("CLAUDE_WRONG_MACHINE_BYPASS") == "1":
        return 0
    ev = hooklib.read_event()
    if ev is None:
        return 0
    cmd = ev.command
    platform = detect_platform()
    if platform == "unknown":
        return 0
    msg = check(cmd, platform)
    if not msg:
        return 0
    host, user = OTHER_MACHINE.get(platform, (None, None))
    if host and user:
        msg += (
            f"\n\nRun on the right machine instead:\n"
            f"  ssh {user}@{host} {shlex.quote(cmd)}\n\n"
            f"Or set CLAUDE_WRONG_MACHINE_BYPASS=1 in this session to override."
        )
    if usage_log is not None:
        try:
            first = (shlex.split(cmd) or [""])[0] if cmd else ""
        except Exception:
            first = (cmd.split() or [""])[0] if cmd else ""
        usage_log.log_event(
            "Bash",
            event="PreToolUse",
            outcome="deny",
            detail=f"wrong-machine:{platform}:{first}"[:200],
            session_id=ev.session_id,
            cwd=ev.cwd,
        )
    print(msg, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
