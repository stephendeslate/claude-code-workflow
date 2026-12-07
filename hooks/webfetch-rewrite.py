#!/usr/bin/env python3
"""
PreToolUse hook on WebFetch: route every WebFetch through `lfetch` instead.

Why:
  - Built-in WebFetch refuses localhost and respects robots.txt, both
    blockers when testing your own apps. lfetch (the local sister tool)
    bypasses those.
  - User chose "always use my local web fetch" 2026-05-07. This hook
    enforces that as a hard guarantee, not a CLAUDE.md hint Claude
    might forget.

Mechanism mirrors read-image-rewrite.py: hooks have no `replace tool
result` field, so we use `permissionDecision: deny` with
`permissionDecisionReason` carrying the lfetch output. Claude sees the
reason as feedback in place of the WebFetch result, indistinguishable
in effect from a normal tool response.

Env knobs:
  CLAUDE_LFETCH_BYPASS=1   pass through (use built-in WebFetch this session)
  CLAUDE_LFETCH_JS=1       always run lfetch with --js (Playwright)
  CLAUDE_LFETCH_STRIP=1    always run lfetch with --strip (gemma4:e4b)

Fail-open: if lfetch errors or times out, exit 0 with no decision and
let the built-in WebFetch try. Better to get content than to fail
entirely.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

LFETCH_BIN = Path.home() / ".local" / "bin" / "lfetch"
LFETCH_TIMEOUT = 60  # raw fetch is fast; --js can take 30-45s
# --strip runs a local model over the page: gemma4:e4b took p50 59 s / p90 104 s / max 116 s on long
# pages (bake-off v3, 2026-12-05). Owner decision 2026-12-05: a strip may block up to ~2 min.
# The hook's own timeout in settings.json must stay above this (test_strip_timeouts).
LFETCH_STRIP_TIMEOUT = 125


def lfetch_timeout(strip: bool) -> int:
    return LFETCH_STRIP_TIMEOUT if strip else LFETCH_TIMEOUT


def _passthrough() -> int:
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


def _format_reason(url: str, body: str, used_flags: list[str]) -> str:
    flag_note = (" with " + " ".join(used_flags)) if used_flags else ""
    return (
        f"[WebFetch intercepted by webfetch-rewrite hook — "
        f"fetched via local lfetch{flag_note} instead of built-in WebFetch. "
        f"This bypasses robots.txt and supports localhost. URL: {url}]\n\n"
        f"{body}"
    )


def main() -> int:
    raw = sys.stdin.read()
    try:
        env = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return _passthrough()

    if env.get("tool_name") != "WebFetch":
        return _passthrough()

    if os.environ.get("CLAUDE_LFETCH_BYPASS"):
        return _passthrough()

    url = (env.get("tool_input") or {}).get("url")
    if not isinstance(url, str) or not url.strip():
        return _passthrough()

    if not LFETCH_BIN.is_file() and not LFETCH_BIN.is_symlink():
        print(
            f"webfetch-rewrite: lfetch missing at {LFETCH_BIN} — passing "
            f"through to built-in WebFetch",
            file=sys.stderr,
        )
        return _passthrough()

    args = [str(LFETCH_BIN)]
    used_flags: list[str] = []
    if os.environ.get("CLAUDE_LFETCH_JS"):
        args.append("--js")
        used_flags.append("--js")
    if os.environ.get("CLAUDE_LFETCH_STRIP"):
        args.append("--strip")
        used_flags.append("--strip")
    args.append(url)

    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=lfetch_timeout("--strip" in used_flags),
        )
    except subprocess.TimeoutExpired:
        print(
            f"webfetch-rewrite: lfetch timed out after {lfetch_timeout('--strip' in used_flags)}s "
            f"on {url} — passing through",
            file=sys.stderr,
        )
        return _passthrough()
    except Exception as e:
        print(f"webfetch-rewrite: lfetch failed: {e!r}", file=sys.stderr)
        return _passthrough()

    if proc.returncode != 0:
        print(
            f"webfetch-rewrite: lfetch rc={proc.returncode} on {url}, "
            f"stderr={proc.stderr[:200]!r} — passing through",
            file=sys.stderr,
        )
        return _passthrough()

    body = proc.stdout
    if not body.strip():
        # Empty response — let built-in try, it may handle differently.
        print(
            f"webfetch-rewrite: lfetch returned empty body on {url} — "
            f"passing through",
            file=sys.stderr,
        )
        return _passthrough()

    return _deny(_format_reason(url, body, used_flags))


if __name__ == "__main__":
    sys.exit(main())
