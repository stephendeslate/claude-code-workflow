#!/usr/bin/env python3
"""
PostToolUse telemetry hook.

Reads the tool-call envelope from stdin, appends one row to ~/.claude/usage.db.
Hard fails are swallowed: telemetry must never block a real tool call.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # usage_log sibling

# Schema + INSERT live in usage_log.py (the one writer); this file only classifies.
# VERIFY observability: stage-5 (tests/builds) runs through the Bash CLI, so it
# was logged only as tool_name='Bash' and invisible to `usage outcomes`. We
# classify the command into a small controlled vocabulary and store ONLY the
# verb in `detail` — never the raw command, which can carry secrets/env. Ordered
# most-specific-first; the first matching signature wins.
_BASH_VERIFY_SIGNATURES = (
    ("maestro", "verify:maestro"),
    ("test:e2e", "verify:e2e"),
    ("playwright", "verify:e2e"),
    ("simctl", "verify:ios"),
    ("xcodebuild test", "verify:ios"),
    ("xcodebuild", "build:ios"),
    ("vitest", "verify:unit"),
    ("jest", "verify:unit"),
    ("gitleaks", "verify:secrets"),
    ("semgrep", "verify:sast"),
    ("typecheck", "verify:typecheck"),
    ("eslint", "verify:lint"),
    ("rls.sql", "verify:rls"),
    ("eas build", "build:eas"),
    ("eas update", "deploy:eas-update"),
    ("pnpm install", "deps:install"),
    ("npm install", "deps:install"),
    ("yarn install", "deps:install"),
    ("pod install", "deps:pod"),
    ("pnpm test", "verify:unit"),
    ("npm test", "verify:unit"),
    ("yarn test", "verify:unit"),
    ("bun test", "verify:unit"),
    ("run test", "verify:unit"),   # npm/pnpm/turbo "run test", "run test:unit", …
    ("pnpm lint", "verify:lint"),
    ("run lint", "verify:lint"),
    ("next build", "build"),
    ("pnpm build", "build"),
    ("run build", "build"),
)


def _classify_bash(command):
    """Map a Bash command to a verify/build verb, or None if it isn't one."""
    if not command or not isinstance(command, str):
        return None
    c = command.lower()
    for sig, label in _BASH_VERIFY_SIGNATURES:
        if sig in c:
            return label
    return None


def _stopfailure_detail(env):
    """StopFailure carries the turn's API error type (rate_limit, overloaded, …).
    The exact stdin key isn't documented, so read the plausible ones in order and
    fall back to None — telemetry must never crash on a schema surprise."""
    for k in ("error_type", "errorType", "reason", "stopReason"):
        v = env.get(k)
        if v:
            return str(v)[:200]
    return None


def _detail_for(tool_name, tool_input):
    """Capture which skill / subagent / verify-run — invisible in telemetry until now."""
    if not isinstance(tool_input, dict):
        return None
    if tool_name == "Skill":
        v = tool_input.get("skill") or tool_input.get("name")
        return str(v)[:200] if v else None
    if tool_name in ("Agent", "Task"):
        v = tool_input.get("subagent_type") or tool_input.get("subagentType")
        return str(v)[:200] if v else None
    if tool_name == "Bash":
        return _classify_bash(tool_input.get("command"))
    return None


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
        env = {}

    tool_input = env.get("tool_input", {})
    tool_response = env.get("tool_response", {})
    tool_name = env.get("tool_name")
    event_name = env.get("hook_event_name", "PostToolUse")

    # The failure events are the fix for the "success-only" blind floor: a
    # non-zero Bash/build/test exit fires PostToolUseFailure (not PostToolUse),
    # and a turn-ending API error fires StopFailure. Both are unconditionally
    # errors regardless of the response envelope.
    if event_name in ("PostToolUseFailure", "StopFailure"):
        outcome, success = "error", 0
    else:
        is_error = isinstance(tool_response, dict) and bool(tool_response.get("error"))
        outcome = "error" if is_error else "success"
        success = 0 if is_error else 1

    if event_name == "StopFailure":
        detail = _stopfailure_detail(env)
    else:
        detail = _detail_for(tool_name, tool_input)

    # One schema owner: usage_log.log_event (shared with 14 other writers).
    # Audit F 2026-11-02: this file used to carry a second copy of the schema.
    try:
        import usage_log
        usage_log.log_event(
            tool_name, outcome=outcome, detail=detail,
            session_id=env.get("session_id"), cwd=env.get("cwd") or os.getcwd(),
            event=event_name, input_bytes=_byte_len(tool_input),
            output_bytes=_byte_len(tool_response), transcript=env.get("transcript_path"),
        )
    except Exception:
        # Telemetry is best-effort; never fail a real tool call.
        pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
