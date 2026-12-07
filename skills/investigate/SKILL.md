---
description: Force verify-don't-assume discipline. Pre-injects current git state so the analysis starts from observed reality, not inference. Use when investigating a bug, claiming what a system does, or before making non-trivial recommendations. ALSO use when the user asks state-discovery questions like "are there X", "is there Y", "what's the state of Z", "what's currently in production", "what's been done so far", "do we have W", "what festivals/projects/migrations/etc. are upcoming" — any question whose answer depends on observable reality, not assumption.
---

## Current state (pre-injected)

- Branch: !`git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "(not a git repo)"`
- Uncommitted changes:
!`git status --short 2>/dev/null || echo "(no git)"`
- Recent commits:
!`git log --oneline -10 2>/dev/null || echo "(no git)"`
- Diff summary:
!`git diff HEAD --stat 2>/dev/null || true`

## Instructions

Investigate the problem the user described, applying the no-assumptions discipline:

1. **Every claim about current state needs a directly observed source.** Cite `file:line` for code claims, paste command output for runtime claims, paste row counts for DB claims. Do NOT paraphrase code from memory.

2. **Forbidden moves:**
   - "X probably has Y" → query/read/observe Y first
   - "this should fall back to Z" → trigger the path and confirm Z
   - "the table is empty" → run the count
   - "feature exists on web" → load the page and verify

3. **Before stating a fact, ask yourself: what did I actually observe in this session that proves this?** If the honest answer is "nothing — I'm inferring from related code," either say so explicitly or verify before claiming.

4. **When verification needs DB / browser / device access you don't have, ask the user to run the check or grant access rather than guessing.**

5. **Output structure:** Findings (with citations) → Hypothesis (only after findings) → Recommended fix (only after hypothesis) → Verification step the user can run to confirm the fix worked.

This skill exists because the user has corrected the same lapse multiple times across projects. Treat the discipline as load-bearing.
