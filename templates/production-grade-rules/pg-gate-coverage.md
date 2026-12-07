---
paths:
  - "**/.claude/test-config.json"
  - ".claude/test-config.json"
---

# Gate coverage must match what the standard requires

When a session touched money, auth, or migrations (`criticalPathsTouched`), the gate's **production tier** must include all four blocking checks:

| Check id | What it runs | Must be present when |
|----------|-------------|----------------------|
| `e2e` | `pnpm test:e2e` | criticalPathsTouched |
| `rls` | DB-backed RLS suite | criticalPathsTouched |
| `secrets` | `gitleaks detect` | always |
| `payment-integrity` | payment unit/integration suite | criticalPathsTouched (payment* or webhooks/**) |

## Honesty rule — do not gate on a red or unverified check

Never add a check to `test-config.json` that is known to be failing or that has never been run against the current codebase. A gate that always exits 0 because the suite is broken is worse than no gate — it creates false confidence.

If a check cannot be made green before shipping, set it to `warn` (not `block`) until it is verified, and open a TASKS.md item to promote it to `block`.

## How `before-done.py` uses this file

`before-done.py` reads `test-config.json` and runs the ordered command list. With `"runOnStop": true`, it blocks the Stop event if any `block`-tier command exits non-zero. The tiered gate logic (always / criticalPathsTouched) is described in `~/dotfiles/docs/production-grade-standard.md` and enforced by `before-done.py`.

## Standard reference

`~/dotfiles/docs/production-grade-standard.md` — the `enforcement` column defines which rows are `block` vs `warn` and which trigger is `always` vs `criticalPathsTouched`.
