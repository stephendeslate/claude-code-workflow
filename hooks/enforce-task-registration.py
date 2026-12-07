#!/usr/bin/env python3
"""
PreToolUse hook: enforce file-level locking from TASKS.md.

Fires on Edit / Write / MultiEdit (configured by matcher in settings.json).
Reads `~/.claude/projects/{cwd-slug}/TASKS.md` and denies the edit if the
target file is claimed by an active task whose Owner field starts with a
session_id different from this session's. Allows otherwise.

TASKS.md task block format expected (see CLAUDE.md):

    ### TASK-007: Phase 7a — ltranscribe
    - **Status:** in-progress
    - **Owner:** opus-session-2026-05-05-phase7a — local audio transcription
    - **Files:** ~/dotfiles/bin/ltranscribe, scripts/install-...sh

Match policy on Files entries:
- exact path match
- target's basename equals an entry's basename (catches relative-vs-absolute)
- target absolute path ends with the entry (suffix match for partial paths)

Active means status is `claimed` or `in-progress`. Done/blocked/open are ignored.

Failure modes are all `allow` (never block on parser bugs):
- TASKS.md missing → allow
- malformed TASKS.md → allow
- ambiguous owner → allow
- file path missing from tool_input → allow
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

# Best-effort import of the shared telemetry writer (sibling module). Used to
# record deny events (which never reach the PostToolUse logger) and to detect
# dormant sessions whose locks have gone stale. Never let it break the hook.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import usage_log
except Exception:  # pragma: no cover
    usage_log = None

# A lock whose owning session hasn't emitted telemetry within this window is
# treated as stale (dormant/crashed session) and no longer blocks live work.
LOCK_TTL_SECONDS = int(os.environ.get("CLAUDE_LOCK_TTL_SECONDS") or 14400)  # 4h

ACTIVE_STATUSES = {"claimed", "in-progress"}
TARGET_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

# --- shared-infra cross-machine lock (the dotfiles tree) -------------------
# Concurrent sessions across Mac + evo coordinate edits to the SHARED dotfiles
# tree via dflock on evo (the cwd-slug TASKS board can't see across machines).
# Short TTL + per-file heartbeat-via-cache: an active session keeps its lock
# fresh; a dead session's lock frees within the TTL. DENY only on a confirmed
# live conflict; FAIL-OPEN on everything else. Escape hatch: CLAUDE_DFLOCK_SKIP=1.
SHARED_LOCK_TTL = int(os.environ.get("DFLOCK_SHARED_TTL_SECONDS") or 1800)   # 30 min
HEARTBEAT_S = int(os.environ.get("DFLOCK_HEARTBEAT_SECONDS") or 300)         # 5 min


def _infra_roots():
    raw = os.environ.get("DFLOCK_INFRA_ROOTS")
    parts = raw.split(":") if raw else ["~/dotfiles", "/home/dev/dotfiles"]
    out = []
    for p in parts:
        try:
            out.append(Path(p).expanduser().resolve())
        except Exception:
            continue
    return out


def _is_evo() -> bool:
    try:
        import socket
        return socket.gethostname().split(".")[0].lower() in ("evo-x2", "evo")
    except Exception:
        return False


def _dflock_argv(args):
    bin_ = os.environ.get("DFLOCK_BIN") or str(Path(__file__).resolve().parent.parent / "bin" / "dflock")
    if os.environ.get("DFLOCK_LOCAL") or _is_evo():
        return [sys.executable, bin_] + args
    return ["ssh", "-o", "ConnectTimeout=3", "-o", "BatchMode=yes",
            "dev@evo-x2", "/home/dev/dotfiles/bin/dflock"] + args


def _run_dflock(args):
    import subprocess
    try:
        p = subprocess.run(_dflock_argv(args), capture_output=True, text=True, timeout=6)
        return (p.returncode, (p.stdout or "").strip())
    except Exception:
        return (None, None)


def _warn_anomaly(msg: str) -> None:
    try:
        p = Path(os.environ.get("CLAUDE_ANOMALIES_LOG") or (Path.home() / ".claude" / "anomalies.log"))
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(f"DFLOCK-INCONCLUSIVE: {msg}\n")
    except Exception:
        pass


def _cache_path(session_id: str) -> Path:
    d = Path(os.environ.get("DFLOCK_CACHE_DIR") or (Path.home() / ".claude" / ".dflock-cache"))
    return d / (re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)[:120] + ".json")


def _shared_infra_lock_decision(file_path, session_id):
    """Deny-reason iff `file_path` is in the shared dotfiles tree AND dflock
    confirms a different LIVE session holds it. None (allow) otherwise — including
    any error. Fail-open is the invariant."""
    try:
        if not session_id or os.environ.get("CLAUDE_DFLOCK_SKIP"):
            return None
        try:
            target = Path(file_path).resolve()
        except Exception:
            return None
        root = None
        for r in _infra_roots():
            if target == r or r in target.parents:
                root = r
                break
        if root is None:
            return None  # not shared infra
        key = "dotfiles:" + target.relative_to(root).as_posix()
        cache = _cache_path(session_id)
        now = int(time.time())
        data = {}
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if isinstance(data.get(key), int) and (now - data[key]) < HEARTBEAT_S:
            return None  # cached + fresh → allow (no consult)
        rc, out = _run_dflock(["acquire", key, session_id, "--ttl", str(SHARED_LOCK_TTL)])
        if rc == 0 and out and "GRANTED" in out:
            try:
                data[key] = now
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(data), encoding="utf-8")
            except Exception:
                pass
            return None
        if rc == 1 and out and out.startswith("HELD"):
            held = (out.splitlines() or [out])[0]
            return (f"`{file_path}` is being edited by another session on the shared "
                    f"dotfiles tree ({held}). This is the cross-machine lock that prevents "
                    f"duplicate work across your Mac + evo sessions. Coordinate or wait; "
                    f"override with CLAUDE_DFLOCK_SKIP=1. (Your session: {session_id}.)")
        _warn_anomaly(f"dflock inconclusive for {key} (rc={rc}) — allowing edit")
        return None
    except Exception as e:
        _warn_anomaly(f"shared-infra lock check raised ({e}) — allowing edit")
        return None


def cwd_to_slug(cwd: str) -> str:
    """Mirror Claude Code's project-storage slugging: '/a/b/c' -> '-a-b-c'."""
    return cwd.replace("/", "-")


def parse_active_tasks(text: str) -> list[dict]:
    """Yield {status, owner_session, files} for each task whose status is active."""
    tasks: list[dict] = []
    current: dict | None = None
    for line in text.splitlines():
        if line.startswith("### TASK"):
            if current is not None:
                tasks.append(current)
            current = {"status": None, "owner_session": None, "files": []}
            continue
        if current is None:
            continue
        m = re.match(r"^- \*\*Status:\*\*\s*(\S+)", line)
        if m:
            current["status"] = m.group(1).lower().strip("`")
            continue
        m = re.match(r"^- \*\*Owner:\*\*\s*(.+)$", line)
        if m:
            owner = m.group(1).strip()
            # Owner format: "{session_id} — description" (em-dash) or "{session_id} - description"
            sep = "—" if "—" in owner else " - " if " - " in owner else None
            current["owner_session"] = owner.split(sep, 1)[0].strip() if sep else owner.split(None, 1)[0].strip()
            continue
        m = re.match(r"^- \*\*Files:\*\*\s*(.+)$", line)
        if m:
            raw = m.group(1).strip()
            # Comma-separated, optionally backtick-wrapped, optionally brace-grouped
            # We don't expand braces; we just normalize the comma separation.
            for piece in raw.split(","):
                p = piece.strip().strip("`").strip()
                if p:
                    current["files"].append(p)
    if current is not None:
        tasks.append(current)
    return [t for t in tasks if (t.get("status") or "") in ACTIVE_STATUSES]


def file_matches(target: str, claim_paths: list[str]) -> str | None:
    """Return the matching claim_path if target is claimed, else None."""
    target_abs = os.path.abspath(os.path.expanduser(target))
    target_base = os.path.basename(target_abs)
    for cp in claim_paths:
        cp_clean = cp.strip().strip("`").strip()
        if not cp_clean:
            continue
        cp_abs = os.path.abspath(os.path.expanduser(cp_clean)) if "/" in cp_clean else None
        if cp_abs and cp_abs == target_abs:
            return cp
        if cp_clean == target_base:
            return cp
        # Suffix match for partial paths like "bin/lstitch"
        if "/" in cp_clean and target_abs.endswith("/" + cp_clean.lstrip("/")):
            return cp
    return None


def emit_decision(decision: str, reason: str = "") -> None:
    out = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
        }
    }
    if reason:
        out["hookSpecificOutput"]["permissionDecisionReason"] = reason
    print(json.dumps(out))


def main() -> int:
    raw = sys.stdin.read()
    try:
        env = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return 0  # malformed → allow

    if env.get("tool_name") not in TARGET_TOOLS:
        return 0

    tool_input = env.get("tool_input") or {}
    file_path = tool_input.get("file_path") or tool_input.get("path") or tool_input.get("notebook_path")
    if not file_path:
        return 0

    cwd = env.get("cwd") or ""
    if not cwd:
        return 0

    session_id = env.get("session_id") or ""

    # Shared-infra cross-machine lock (dotfiles tree) — independent of the
    # cwd-slug TASKS board below. Fail-open: only denies on a confirmed conflict.
    _infra_deny = _shared_infra_lock_decision(file_path, session_id)
    if _infra_deny is not None:
        emit_decision("deny", _infra_deny)
        if usage_log is not None:
            try:
                usage_log.log_event(env.get("tool_name") or "Edit", event="PreToolUse",
                                    outcome="deny", detail="dflock-block",
                                    session_id=session_id, cwd=cwd)
            except Exception:
                pass
        return 0

    slug = cwd_to_slug(cwd)
    projects_root = os.environ.get("CLAUDE_PROJECTS_DIR") or os.path.expanduser("~/.claude/projects")
    tasks_path = os.path.join(projects_root, slug, "TASKS.md")
    if not os.path.isfile(tasks_path):
        return 0  # no coordination board → no enforcement

    try:
        text = open(tasks_path, encoding="utf-8", errors="replace").read()
    except OSError:
        return 0

    try:
        active = parse_active_tasks(text)
    except Exception:
        return 0

    for task in active:
        match = file_matches(file_path, task.get("files") or [])
        if match is None:
            continue
        owner_session = (task.get("owner_session") or "").strip()
        if not owner_session:
            continue  # ambiguous claim → allow rather than risk false positive
        if owner_session == session_id:
            return 0  # this session owns it — allow

        # Stale-lock TTL: if the owning session has gone dormant (no telemetry
        # within the TTL), its lock is stale — don't block live work. This fixes
        # the footgun where a crashed session's claim blocks everyone else.
        if usage_log is not None:
            seen = usage_log.last_seen(owner_session)
            # Only auto-release on POSITIVE evidence of dormancy: a real, old
            # last-seen timestamp. `seen is None` means the owner has NO telemetry
            # at all — either a brand-new session that hasn't logged its first row
            # yet, or a DB error — so we do NOT treat it as stale (deny is the
            # conservative direction). A session that actually did work and then
            # died always has telemetry rows, so its lock is still released.
            if seen is not None and (int(time.time()) - seen) > LOCK_TTL_SECONDS:
                age_h = (int(time.time()) - seen) // 3600
                print(
                    f"enforce-task-registration: lock on `{file_path}` held by DORMANT "
                    f"session `{owner_session}` (last seen {age_h}h ago, TTL "
                    f"{LOCK_TTL_SECONDS // 3600}h) — treating as stale and allowing. "
                    f"Release its TASKS.md claim.",
                    file=sys.stderr,
                )
                return 0  # allow

        # Different, still-live session has it — DENY
        emit_decision(
            "deny",
            (
                f"File `{file_path}` is claimed by session `{owner_session}` "
                f"(active task in {tasks_path}, matched `{match}`). "
                f"Wait for that task to complete, coordinate with the other session, "
                f"or update TASKS.md to release the claim. "
                f"Your session_id: `{session_id}`."
            ),
        )
        if usage_log is not None:
            usage_log.log_event(
                env.get("tool_name") or "Edit",
                event="PreToolUse",
                outcome="deny",
                detail=f"task-lock:{owner_session[:12]}:{os.path.basename(file_path)}",
                session_id=session_id,
                cwd=cwd,
            )
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
