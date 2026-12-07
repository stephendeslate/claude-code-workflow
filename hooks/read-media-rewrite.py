#!/usr/bin/env python3
"""
PreToolUse hook on Read: substitute audio/video bytes with a transcript +
keyframe-description markdown, so Claude can "read" media it otherwise can't
open at all (a Read on a .mp4/.mp3 errors out natively).

Tier-1 item from ~/dotfiles/docs/CUSTOM_TOOLS_BACKLOG.md. Sibling of
read-image-rewrite.py; same mechanism, different binaries.

Triggers only when:
  - tool_name == "Read"
  - tool_input.file_path ends in a known audio/video extension
  - env CLAUDE_RAW_MEDIA is unset (escape hatch → raw Read, which then errors)

Pipelines (the l* tools live on EVO; on the Mac they are ltool-forward shims
that ssh the call to EVO, stream stdout back, and fail if EVO is unreachable):
  - audio → `ltranscribe -o txt <file>`                         → transcript
  - video → `ltranscribe -o txt <file>` + `lvideo-frames <file>` → transcript
            + keyframe-description JSON, stitched in-hook (we do NOT use
            lstitch, which needs on-disk JSON files that ltool-forward can't
            share between two separate remote calls).

Video legs are independently skippable:
  - CLAUDE_MEDIA_TRANSCRIPT_ONLY → skip the frames leg
  - CLAUDE_MEDIA_FRAMES_ONLY     → skip the transcript leg

Mechanism: hooks can't replace a tool result, so we `permissionDecision:
"deny"` and put the extracted markdown in `permissionDecisionReason` — Claude
reads the reason in place of the would-be file bytes (identical to
read-image-rewrite.py).

Output is capped at MAX_CHARS (~60 KB) to avoid recreating the giant-Read
token problem on long videos; on truncation we tell Claude how to get the
rest (a leg-specific flag, or the raw file).

Fail-open everywhere: any error / missing tool / EVO unreachable / timeout →
exit 0 with no decision, and the native Read proceeds (which simply errors on
media, i.e. no worse than today).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".opus"}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi"}

# Per-leg subprocess timeout. The settings.json hook timeout is 120s; keep the
# sum of legs under it. Transcription dominates; frames is usually faster.
LEG_TIMEOUT = 110

# Cap on substituted text. Long lectures can produce huge transcripts + frame
# lists; uncapped that would reintroduce the very giant-Read cost this whole
# infra exists to avoid. 60 KB ≈ plenty of a talk while staying bounded.
MAX_CHARS = 60_000

LOCAL_BIN = Path.home() / ".local" / "bin"


def _passthrough() -> int:
    """No decision: the native Read runs as normal."""
    return 0


def _deny(reason: str) -> int:
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }
    sys.stdout.write(json.dumps(payload))
    return 0


def _log(detail: str) -> None:
    """Best-effort telemetry row so media-Read adoption is measurable."""
    try:
        sys.path.insert(0, os.path.expanduser("~/.claude/hooks"))
        import usage_log  # type: ignore

        usage_log.log_event("read-media-rewrite", detail=detail[:200])
    except Exception:
        pass


def _tool(name: str) -> str | None:
    """Resolve an l* tool: PATH first, then ~/.local/bin."""
    found = shutil.which(name)
    if found:
        return found
    cand = LOCAL_BIN / name
    return str(cand) if cand.is_file() else None


def _run(argv: list[str]) -> tuple[bool, str]:
    """Run a media tool; (ok, stdout-or-errnote). Never raises."""
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=LEG_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        return False, f"{argv[0]} timed out after {LEG_TIMEOUT}s"
    except Exception as e:  # noqa: BLE001
        return False, f"{argv[0]} failed: {e!r}"
    if proc.returncode != 0:
        return False, f"{argv[0]} rc={proc.returncode}: {(proc.stderr or '')[:300]!r}"
    return True, proc.stdout


def _cap(text: str, hint: str) -> str:
    if len(text) <= MAX_CHARS:
        return text
    return (
        text[:MAX_CHARS]
        + f"\n\n…[truncated at {MAX_CHARS} chars — {hint}]"
    )


def _frames_to_md(raw_json: str) -> str:
    """Render lvideo-frames JSON as terse keyframe bullets; fall back to raw."""
    try:
        doc = json.loads(raw_json)
    except Exception:
        return raw_json.strip()
    frames = doc.get("frames") if isinstance(doc, dict) else doc
    if not isinstance(frames, list):
        return raw_json.strip()
    lines = []
    for fr in frames:
        if not isinstance(fr, dict):
            lines.append(f"- {fr}")
            continue
        ts = fr.get("timestamp", fr.get("time", fr.get("t", "?")))
        desc = fr.get("description", fr.get("text", fr.get("caption", ""))).strip()
        lines.append(f"- [{ts}] {desc}")
    return "\n".join(lines) if lines else raw_json.strip()


def _banner(path: str, kind: str) -> str:
    return (
        f"[media-Read intercepted by read-media-rewrite hook — {kind} file at "
        f"{path} was processed by the local media pipeline on evo "
        f"(ltranscribe / lvideo-frames) instead of being read as raw bytes]"
    )


def _footer(extra: str = "") -> str:
    base = (
        "---\n"
        "If this is insufficient and you need the raw media, ask the user to "
        "re-run with `CLAUDE_RAW_MEDIA=1` set."
    )
    return (base + " " + extra) if extra else base


def main() -> int:
    raw = sys.stdin.read()
    try:
        env = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return _passthrough()

    if env.get("tool_name") != "Read":
        return _passthrough()
    if os.environ.get("CLAUDE_RAW_MEDIA"):
        return _passthrough()

    file_path = (env.get("tool_input") or {}).get("file_path")
    if not isinstance(file_path, str):
        return _passthrough()
    ext = Path(file_path).suffix.lower()

    is_audio = ext in AUDIO_EXTS
    is_video = ext in VIDEO_EXTS
    if not (is_audio or is_video):
        return _passthrough()

    ltranscribe = _tool("ltranscribe")
    lvideo = _tool("lvideo-frames")

    # ----- audio: transcript only -----
    if is_audio:
        if not ltranscribe:
            print("read-media-rewrite: ltranscribe missing", file=sys.stderr)
            return _passthrough()
        ok, out = _run([ltranscribe, "-o", "txt", file_path])
        if not ok:
            print(f"read-media-rewrite: {out}", file=sys.stderr)
            return _passthrough()
        _log(f"audio {Path(file_path).name}")
        body = _cap(out.strip() or "(empty transcript)",
                    "this is the whole transcript or it was very long")
        return _deny(
            f"{_banner(file_path, 'audio')}\n\n## Transcript\n{body}\n\n{_footer()}"
        )

    # ----- video: transcript + keyframes (legs independently skippable) -----
    want_transcript = not os.environ.get("CLAUDE_MEDIA_FRAMES_ONLY")
    want_frames = not os.environ.get("CLAUDE_MEDIA_TRANSCRIPT_ONLY")

    transcript_md = ""
    frames_md = ""
    got_anything = False

    if want_transcript and ltranscribe:
        ok, out = _run([ltranscribe, "-o", "txt", file_path])
        if ok:
            got_anything = True
            transcript_md = _cap(out.strip() or "(empty transcript)",
                                 "re-run with CLAUDE_MEDIA_TRANSCRIPT_ONLY=1 for the full transcript")
        else:
            print(f"read-media-rewrite: transcript leg: {out}", file=sys.stderr)

    if want_frames and lvideo:
        ok, out = _run([lvideo, file_path])  # default -o - → stdout JSON
        if ok:
            got_anything = True
            frames_md = _cap(_frames_to_md(out),
                             "re-run with CLAUDE_MEDIA_FRAMES_ONLY=1 for all keyframes")
        else:
            print(f"read-media-rewrite: frames leg: {out}", file=sys.stderr)

    if not got_anything:
        # both legs failed/unavailable (e.g. evo unreachable) → fail open
        return _passthrough()

    _log(f"video {Path(file_path).name}")
    sections = [_banner(file_path, "video"), ""]
    sections.append("## Transcript\n" + (transcript_md or "(skipped or unavailable)"))
    sections.append("\n## Keyframe descriptions\n" + (frames_md or "(skipped or unavailable)"))
    sections.append("\n" + _footer(
        "Per-leg flags: CLAUDE_MEDIA_TRANSCRIPT_ONLY=1 or CLAUDE_MEDIA_FRAMES_ONLY=1."
    ))
    return _deny("\n".join(sections))


if __name__ == "__main__":
    sys.exit(main())
