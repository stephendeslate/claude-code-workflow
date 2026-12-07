---
description: Run a verified parallel deep audit of a named scope. Fans the scope across blind lenses, refutes each candidate with independent skeptics, loops until dry, and writes a read-only findings ledger. Use when the user asks to "investigate deeply", "audit the booking flow", "sweep auth", "do a sweep", or wants "round N of fixes" on a named scope. (Absorbed /audit-pass on 2026-11-02.)
---

## What this skill does

Invokes the `audit-sweep` Workflow (cloud Opus fan-out) and turns its returned
ledger into a written artifact. The engine writes NO code — it returns a
verified findings ledger. Fixing stays on the normal path (you fix smallest-first,
then GATE + reviewer).

## Steps

1. **Resolve scope.** Take the scope from the user's request (e.g. "booking flow").
   If no scope is given, ask for one — do not sweep "everything" blindly.

2. **Run the engine.** Invoke the Workflow tool:
   - `name: "audit-sweep"`
   - `args: { "scope": "<the scope>" }`
   The workflow returns a structured ledger object.

3. **Stamp the date.** The workflow cannot read the clock. Add today's date to
   the returned object as `date` (YYYY-MM-DD).

4. **Render + write the ledger.** Pipe the stamped JSON through the render CLI
   and write the result into the TARGET repo (not dotfiles):
   ```bash
   # Write the stamped ledger JSON to a temp file first (a finding's description may
   # contain quotes/newlines that would break an inline echo), then render it.
   cat > /tmp/audit-sweep-ledger.json <<'JSON'
   <stamped-ledger-json>
   JSON
   audit-sweep-render < /tmp/audit-sweep-ledger.json > docs/audits/<YYYY-MM-DD>-<scope-slug>-ledger.md
   ```
   Create `docs/audits/` if absent. Honor the repo's `.claude/style.md` voice in
   any prose you add around it.

5. **Compound memory.** Append one line to
   `<repo>/.claude/agent-memory/audit-sweep/MEMORY.md` (create dirs if
   needed):
   `YYYY-MM-DD: <scope> sweep — N confirmed (by severity), M dropped, K rounds. Areas left: <areasNotExamined>.`

6. **Report to the user.** Summarize: confirmed count by severity, how many
   candidates were refuted/dropped, areas the critic says are still unexamined,
   and the ledger path. Offer to fix the blockers first (separate, gated work).

## This skill is NOT for

- Fixing — it is read-only by design.
- A single PR review (use /code-review).
- A small one-area pass that fits one context (do it inline with /investigate + /done-check).
