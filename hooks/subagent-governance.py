#!/usr/bin/env python3
"""SubagentStop hook — observability for delegated (subagent) work.

The honest scope, forced by a verified Claude Code limitation: Claude Code does
NOT fire PreToolUse/PostToolUse for a subagent's INNER tool calls (open issues
anthropics/claude-code#21460 "[SECURITY] PreToolUse hooks not enforced on
subagent tool calls", #34692). So a subagent's edits/reads bypass the read-guards,
telemetry, and enforce-task-registration that govern the ROOT agent — and that
inner-call gap is NOT closeable from a hook on Claude Code today (only Codex CLI's
SubagentStart/SubagentStop + inner-tool governance closes it; see codex/README.md).

What IS hookable is the subagent LIFECYCLE. This logs a telemetry row when a
subagent finishes, giving observability into delegated work (agent_type, session)
that the PostToolUse-on-* telemetry — which only sees the root's Task dispatch —
cannot. Read `usage subagents` / query usage.db `event='SubagentStop'`.
Fail-open; never blocks.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib


def main() -> int:
    ev = hooklib.read_event()
    if ev is None:
        return 0  # fail-open
    try:
        import usage_log
        agent = ev.get("agent_type") or ev.get("agent_id") or "subagent"
        usage_log.log_event("Subagent", event="SubagentStop", outcome="success",
                            detail=f"subagent:{agent}"[:200],
                            session_id=ev.session_id, cwd=ev.cwd)
    except Exception:
        pass  # observability must never break the session
    return 0


if __name__ == "__main__":
    sys.exit(main())
