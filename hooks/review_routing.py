"""review_routing — the deterministic core of the lq-proof review gate.

Two pure decisions, kept out of before-done.py so they're unit-testable:
  1. review_types_for_paths(paths) → which review-types the changed files REQUIRE.
  2. missing_reviews(required, reviewed) → which required reviews DIDN'T happen.

The gate keys off machine-detectable artifacts (telemetry `event='review'` rows
with `detail='reviewer:<type>'`), never off "the model should have reviewed" —
that distinction is the whole lesson from the lq autopsy.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import freereview_lib as fr  # reuse the one sensitive-path pattern list

CODE_EXT = (".ts", ".tsx", ".js", ".jsx", ".py", ".go", ".rb", ".rs", ".java",
            ".sql", ".sh")


def review_types_for_paths(paths):
    """Required review-types for a set of changed paths. Any code file wants a
    general (correctness) review; sensitive paths (payments/auth/PII) additionally
    require security; schema/migration/SQL additionally require architecture."""
    req = set()
    for p in paths:
        low = p.lower()
        if not low.endswith(CODE_EXT):
            continue
        req.add("correctness")
        if any(pat in low for pat in fr.SENSITIVE_PATH_PATTERNS):
            req.add("security")
        if low.endswith(".sql") or "migration" in low or "schema" in low:
            req.add("architecture")
    return req


def missing_reviews(required, reviewed):
    """Required review-types with no artifact. A `freereview` marker satisfies the
    general 'correctness' lane (it IS a cross-family general review); type markers
    satisfy their own type."""
    satisfied = set(reviewed)
    if "freereview" in reviewed:
        satisfied.add("correctness")
    return {t for t in required if t not in satisfied}


def reviewed_types(usage_db_path, cwd, since_ts):
    """Types that have a reviewer marker in telemetry for this cwd since since_ts.
    Returns a set of the bare type/lane names. Fail-open → empty set on any error."""
    import sqlite3
    done = set()
    try:
        con = sqlite3.connect(str(usage_db_path))
        try:
            rows = con.execute(
                "SELECT detail FROM tool_calls WHERE event='review' AND cwd=? "
                "AND ts>=?", (cwd, since_ts)).fetchall()
        finally:
            con.close()
        for (detail,) in rows:
            if detail and detail.startswith("reviewer:"):
                done.add(detail.split(":", 1)[1])
    except Exception:
        pass
    return done
