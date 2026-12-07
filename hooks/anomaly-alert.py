#!/usr/bin/env python3
"""
PostToolUse hook: alert on unusually large tool responses.

Catches regressions in real time. Specifically: if Phase 3's image-Read
rewrite ever falls back open (Ollama down, hook script error), the next
image read will produce a ~700 KB tool_response and this hook will flag
it on the spot — instead of the user noticing a slow session days later.

Threshold defaults to 100 KB (101_376 B); override via env
CLAUDE_ANOMALY_THRESHOLD_BYTES. Tools listed in CLAUDE_ANOMALY_IGNORE
(comma-separated, default empty) are skipped.

Sinks (best-effort, both):
- Append a single line to ~/.claude/anomalies.log
- Fire notify-send if available

Always exits 0. Never blocks the tool call.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

LOG_PATH = Path.home() / ".claude" / "anomalies.log"
DEFAULT_THRESHOLD = 100 * 1024  # 100 KB
# Image Reads are billed by pixels (~1.5k tokens per downscaled screenshot),
# not by the ~650 KB base64 the PostToolUse payload carries. Counting them
# produced 197 false "anomalies" in one session (audit A3, 2026-11-02).
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def _byte_len(obj) -> int:
    if obj is None:
        return 0
    if isinstance(obj, (bytes, bytearray)):
        return len(obj)
    if isinstance(obj, str):
        return len(obj.encode("utf-8", errors="ignore"))
    try:
        return len(json.dumps(obj, ensure_ascii=False).encode("utf-8", errors="ignore"))
    except Exception:
        return len(str(obj).encode("utf-8", errors="ignore"))


def main() -> int:
    raw = sys.stdin.read()
    try:
        env = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return 0

    tool_name = env.get("tool_name") or "?"
    threshold = int(os.environ.get("CLAUDE_ANOMALY_THRESHOLD_BYTES", DEFAULT_THRESHOLD))
    ignore = {t.strip() for t in os.environ.get("CLAUDE_ANOMALY_IGNORE", "").split(",") if t.strip()}
    if tool_name in ignore:
        return 0
    if tool_name == "Read":
        fp = str((env.get("tool_input") or {}).get("file_path") or "")
        if os.path.splitext(fp)[1].lower() in IMAGE_EXTS:
            return 0

    out_bytes = _byte_len(env.get("tool_response"))
    if out_bytes < threshold:
        return 0

    session_id = env.get("session_id") or "?"
    cwd = env.get("cwd") or "?"
    line = (
        f"{int(time.time())}\t{tool_name}\t{out_bytes}\t{session_id}\t{cwd}\n"
    )

    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import hooklib
            hooklib.rotate_if_over(LOG_PATH, 2 * 1024 * 1024)
        except Exception:
            pass
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass  # never block

    if shutil.which("notify-send"):
        try:
            subprocess.run(
                [
                    "notify-send",
                    "-u",
                    "normal",
                    "-a",
                    "claude-code",
                    f"Large tool_response: {tool_name}",
                    f"{out_bytes:,} B (threshold {threshold:,} B). cwd: {cwd}",
                ],
                timeout=2,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
