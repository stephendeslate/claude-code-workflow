#!/usr/bin/env python3
"""Stop hook: nudge to /new + resume when the current session's context grows
large (quality degrades as the window fills — "context rot"). Tiered on the
latest main turn's cache_read (≈ window fill), debounced per session so it fires
once per NEW tier. ALWAYS non-blocking (exit 0) — never blocks a stop.
Fail-open. Pairs with the session-start backstop for guaranteed visibility.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hooklib

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))


def _tiers() -> list:
    raw = os.environ.get("CLAUDE_SESSION_NUDGE_CTX") or "400000,700000"
    try:
        return sorted(int(x) for x in raw.split(",") if x.strip())
    except Exception:
        return [400000, 700000]


def _state_path(session_id: str) -> Path:
    base = os.environ.get("CLAUDE_SESSION_GIRTH_STATE")
    if base:
        return Path(base) / session_id
    return Path.home() / ".claude" / ".session-girth" / session_id


def main() -> int:
    ev = hooklib.read_event()
    if ev is None:
        return 0
    try:
        import token_usage as tu
        sid = ev.session_id
        cwd = ev.cwd
        jsonl = tu.resolve_session_jsonl(sid, cwd)
        if not jsonl:
            return 0
        st = tu.session_stats(jsonl)
        ctx = st["last_ctx_tokens"]
        tiers = _tiers()
        crossed = max([t for t in tiers if ctx >= t], default=0)
        if not crossed:
            return 0
        sp = _state_path(sid)
        try:
            prev = int(sp.read_text())
        except Exception:
            prev = 0
        if crossed <= prev:
            return 0  # already nudged at this (or a higher) tier
        try:
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_text(str(crossed))
        except OSError:
            pass
        print(f"[session-girth] Context is large (~{ctx // 1000}k tokens, "
              f"{st['turns']} turns). Quality degrades as the window fills — "
              f"consider `/new` + resume from TASKS.md, or `/compact` at the "
              f"next boundary.", file=sys.stderr)
        return 0
    except Exception:
        return 0


if __name__ == "__main__":
    sys.exit(main())
