"""hooklib — the single Claude Code hook-payload adapter.

Every PreToolUse hook parses the same stdin JSON and emits the same decision
shapes; before this, that parsing was re-rolled inconsistently across ~8 hooks
(two different ways to read `file_path`, `json.load(sys.stdin)` copied everywhere).
Centralizing it here gives:
  (a) one place to fix a schema quirk,
  (b) uniform fail-open behavior (a garbage payload never crashes a hook), and
  (c) THE seam for a future non-Claude-Code harness — point read_event()/emit()
      at a different schema and the hooks themselves don't change.

Stdlib only. Import from a hook with:
    sys.path.insert(0, str(Path(__file__).resolve().parent)); import hooklib
"""
from __future__ import annotations

import json
import os
import sys

# Which harness is invoking us. Block protocol differs:
#   claude (default) — `hookSpecificOutput` JSON decision (exit 0)
#   codex / kiro     — exit 2 + stderr reason
#   grok             — reads .claude/ hooks natively, but whether it honours
#                      Claude's JSON or blocks by exit-2 (like the grok-cli
#                      project) is unverified → emit BOTH (belt-and-braces).
# Set HOOK_HARNESS=<name> in the harness's hooks.json command line (explicit,
# reliable — no env-sniffing that could misfire under Claude). The delta lives
# here so the SAME guard scripts run everywhere.
HARNESS = os.environ.get("HOOK_HARNESS", "claude").lower()


class Event:
    """Normalized view of a hook payload. New accessors added here (not in hooks)
    are where a second harness's schema would be mapped in."""

    __slots__ = ("raw", "tool_name", "tool_input")

    # NOTE: __slots__ lists only instance attributes set in __init__. The
    # accessors below are @property descriptors on the class, so they don't
    # need slots — adding them here would shadow the property and break it.

    def __init__(self, raw: dict | None):
        self.raw = raw or {}
        self.tool_name = self.raw.get("tool_name")
        self.tool_input = self.raw.get("tool_input") or {}

    @property
    def file_path(self) -> str:
        return self.tool_input.get("file_path") or ""

    @property
    def command(self) -> str:
        return self.tool_input.get("command") or ""

    @property
    def bounded(self) -> bool:
        """True when the caller passed an explicit offset/limit — it is already
        slicing the read on purpose, so a read-guard must NOT intercept it."""
        return (self.tool_input.get("offset") is not None
                or self.tool_input.get("limit") is not None)

    @property
    def tool_response(self) -> dict:
        """The tool's result envelope (PostToolUse / PostToolUseFailure). Always a
        dict so callers can .get() safely even on a garbage/absent response."""
        tr = self.raw.get("tool_response")
        return tr if isinstance(tr, dict) else {}

    @property
    def compact_trigger(self) -> str:
        """PreCompact/PostCompact: what triggered compaction — "manual" | "auto" | ""."""
        return self.raw.get("trigger") or ""

    @property
    def cwd(self) -> str:
        return self.raw.get("cwd") or ""

    @property
    def session_id(self) -> str:
        return self.raw.get("session_id") or ""

    def get(self, key, default=None):
        return self.raw.get(key, default)


def read_event(stream=None) -> Event | None:
    """Parse the hook payload from stdin. Returns an Event, or None on ANY parse
    error — the caller treats None as fail-open (return 0, let the built-in run)."""
    try:
        return Event(json.load(stream if stream is not None else sys.stdin))
    except Exception:
        return None


def deny(reason: str, event_name: str = "PreToolUse", *,
         log_detail: str | None = None, tool_name: str = "Read",
         session_id: str | None = None, cwd: str | None = None) -> None:
    """Block a tool call, carrying a substitute/nudge. The one place the block
    protocol is written, so a guard script is harness-agnostic:
      - Claude Code (default): emit a `hookSpecificOutput` deny JSON, return
        normally (the caller's `return 0` stands — unchanged behavior).
      - Codex CLI / Kiro (`HOOK_HARNESS=codex`): print the reason to stderr and
        exit 2 (their block protocol); the caller's later `return 0` is skipped.
    With `log_detail`, a telemetry row (outcome=deny) is recorded best-effort —
    before 2026-11-02 only wrong-machine/enforce-task logged denies, so the read
    guards' firings were invisible (20 deny rows all-time).
    """
    payload = json.dumps({"hookSpecificOutput": {
        "hookEventName": event_name,
        "permissionDecision": "deny",
        "permissionDecisionReason": reason}})
    def _log():
        # AFTER the block is emitted: a slow or VACUUM-locked usage.db must
        # never delay a deny (review 2026-11-02). Best-effort, swallowed.
        if log_detail:
            try:
                import usage_log  # sibling module in hooks/
                usage_log.log_event(tool_name, outcome="deny", detail=log_detail[:200],
                                    session_id=session_id, cwd=cwd, event=event_name)
            except Exception:
                pass
    if HARNESS == "grok":
        # Unverified which protocol Grok Build uses → do both: emit the JSON
        # (honoured if Grok emulates Claude) AND stderr+exit-2 (if it blocks by
        # exit code). exit 2 is the designated block code across these harnesses,
        # so this blocks either way and preserves the substitute/nudge text.
        print(payload, flush=True)
        print(reason, file=sys.stderr)
        _log()
        sys.exit(2)
    if HARNESS in ("codex", "kiro"):
        print(reason, file=sys.stderr, flush=True)
        _log()
        sys.exit(2)
    print(payload, flush=True)
    _log()


def passthrough() -> None:
    """Explicit no-op: emit nothing so the built-in tool runs. For readability at
    a hook's early-return sites."""
    return None


def add_context(text: str, event_name: str) -> None:
    """Feed text back to Claude as additionalContext. Used by Post* / SessionStart
    hooks (e.g. postcompact-restore) to re-inject state a compaction dropped. Unlike
    deny(), this never blocks and never exits — it just prints the JSON envelope."""
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": event_name,
        "additionalContext": text}}))


def rotate_if_over(path, max_bytes: int) -> bool:
    """Size-capped single-generation rotation: when `path` exceeds max_bytes,
    rename it to `path.1` (replacing any previous .1). Returns True if rotated.
    Never raises (2026-11-02: .tasks-push.log and anomalies.log grew unbounded)."""
    try:
        from pathlib import Path as _P
        p = _P(path)
        if not p.is_file() or p.stat().st_size <= max_bytes:
            return False
        p.replace(p.with_name(p.name + ".1"))
        return True
    except Exception:
        return False
