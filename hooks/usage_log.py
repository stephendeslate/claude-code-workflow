#!/usr/bin/env python3
"""
usage_log — shared best-effort writer for ~/.claude/usage.db.

Single source of schema truth for the telemetry table, used by:
  - telemetry.py        (PostToolUse success/error rows)
  - enforce-task-registration.py / wrong-machine.py  (PreToolUse deny rows)
  - ltranscribe / lvideo-frames / lstitch            (local media-tool rows)

telemetry.py (the hot PostToolUse path) delegates here too since 2026-11-02, so this
module is the single schema owner.
zero import dependency; this module exists so the *other* callers — which
previously never reached any logger — can record `outcome` and `detail`.

Design rules:
  - Every public call is best-effort: it MUST NOT raise. Telemetry can never
    break a real tool call or hook decision.
  - Schema changes are additive + idempotent (guarded ALTER), so old rows and
    old code keep working.
  - DB path is `$CLAUDE_USAGE_DB` if set (tests), else ~/.claude/usage.db.
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

# Table + core indexes. NOTE: the index on `outcome` is created *after* the
# ALTER in ensure_schema(), because a legacy table won't have that column yet
# and `CREATE INDEX ... (outcome)` would fail against it.
_BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS tool_calls (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            INTEGER NOT NULL,
    session_id    TEXT,
    transcript    TEXT,
    cwd           TEXT,
    event         TEXT,
    tool_name     TEXT,
    input_bytes   INTEGER,
    output_bytes  INTEGER,
    success       INTEGER,
    outcome       TEXT,
    detail        TEXT
);
CREATE INDEX IF NOT EXISTS idx_tool_calls_ts       ON tool_calls(ts);
CREATE INDEX IF NOT EXISTS idx_tool_calls_tool     ON tool_calls(tool_name);
CREATE INDEX IF NOT EXISTS idx_tool_calls_session  ON tool_calls(session_id);
"""

# Added by the v1 hardening; applied to pre-existing DBs via guarded ALTER.
_ADDED_COLUMNS = (("outcome", "TEXT"), ("detail", "TEXT"))


def db_path() -> Path:
    return Path(os.environ.get("CLAUDE_USAGE_DB") or (Path.home() / ".claude" / "usage.db"))


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the table if absent and add any missing v1 columns. Idempotent."""
    conn.executescript(_BASE_SCHEMA)
    existing = {row[1] for row in conn.execute("PRAGMA table_info(tool_calls)")}
    for name, decl in _ADDED_COLUMNS:
        if name not in existing:
            conn.execute(f"ALTER TABLE tool_calls ADD COLUMN {name} {decl}")
    # Safe now that `outcome` is guaranteed to exist.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tool_calls_outcome ON tool_calls(outcome)")


def migrate() -> bool:
    """Apply the additive migration to the live DB. Returns True on success."""
    try:
        path = db_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=2.0)
        try:
            ensure_schema(conn)
            conn.commit()
        finally:
            conn.close()
        return True
    except Exception:
        return False


def log_event(
    tool_name: str,
    *,
    outcome: str = "success",
    detail: str | None = None,
    session_id: str | None = None,
    cwd: str | None = None,
    event: str = "PostToolUse",
    input_bytes: int = 0,
    output_bytes: int = 0,
    transcript: str | None = None,
) -> None:
    """Append one row. Best-effort; never raises.

    `outcome` is one of success | error | deny. `success` (legacy int column)
    is derived from it so old `usage` queries keep working.
    """
    try:
        success = 0 if outcome in ("error", "deny") else 1
        row = (
            int(time.time()),
            session_id,
            transcript or os.environ.get("CLAUDE_TRANSCRIPT_PATH"),
            cwd or os.getcwd(),
            event,
            tool_name,
            int(input_bytes or 0),
            int(output_bytes or 0),
            success,
            outcome,
            detail,
        )
        path = db_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=2.0)
        try:
            ensure_schema(conn)
            conn.execute(
                "INSERT INTO tool_calls "
                "(ts, session_id, transcript, cwd, event, tool_name, "
                " input_bytes, output_bytes, success, outcome, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                row,
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        # Telemetry is best-effort; swallow everything.
        pass


def last_seen(session_id: str) -> int | None:
    """Most recent telemetry `ts` for a session_id, or None if never seen.

    Used by enforce-task-registration to detect dormant sessions whose TASKS.md
    file-locks have gone stale. Best-effort: returns None on any error.
    """
    if not session_id:
        return None
    try:
        conn = sqlite3.connect(str(db_path()), timeout=2.0)
        try:
            row = conn.execute(
                "SELECT MAX(ts) FROM tool_calls WHERE session_id = ?", (session_id,)
            ).fetchone()
            return int(row[0]) if row and row[0] is not None else None
        finally:
            conn.close()
    except Exception:
        return None


if __name__ == "__main__":  # `python3 usage_log.py` runs the migration
    print("migrated" if migrate() else "migration failed")
