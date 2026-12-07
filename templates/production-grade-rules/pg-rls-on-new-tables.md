---
paths:
  - "supabase/migrations/**/*.sql"
---

# Every new table must have RLS enabled (default-deny)

Every `CREATE TABLE` in a migration must be accompanied by:

1. `ALTER TABLE <name> ENABLE ROW LEVEL SECURITY;`
2. At least one explicit `CREATE POLICY` — do **not** leave a table with RLS enabled but zero policies (that blocks all access silently). The default-deny guarantee means no policy = no access; that is intentional, but only valid once explicit policies are in place.

## Isolation tests before merge

Any new table that touches user data (has a user-scoped FK or stores user content) requires a **negative cross-actor isolation test** before merge: a query authenticated as user B must not return rows belonging to user A.

Concrete checklist:
- `ALTER TABLE … ENABLE ROW LEVEL SECURITY;` present in the same migration file.
- At least one `CREATE POLICY` (SELECT / INSERT / UPDATE / DELETE as appropriate).
- No bare `USING (true)` policies — if open-read is genuinely needed, scope to authenticated via `USING (auth.uid() IS NOT NULL)`.
- RLS is per-table, not transitive — check every table introduced by the migration independently.

## Standard reference

`~/dotfiles/docs/production-grade-standard.md` row **rls**: "tenant/actor isolation enforced, default-deny — DB-backed RLS suite exit 0 (needsEnv), block on criticalPathsTouched."
