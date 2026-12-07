---
paths:
  - "**/app.json"
  - "**/app.config.*"
  - "**/docs/CURRENT.md"
  - "**/.claude/test-config.json"
  - "**/package.json"
  - "**/entitlement*.ts"
---

# Product state lives in one generated, gated surface — not in scattered prose

The recurring failure mode: product truth (shipping version, build, feature flags,
what's actually wired) moves fast, but the prose that *asserts* it (CLAUDE.md, plan
headers, MEMORY) lags — and with no gate, agents answer "what's live?" from the
archive. The fix is the **Doc Trust Ladder**: generated facts outrank hand-written
prose, and the prose points at the generated surface instead of restating it.

## The standard

A repo whose product-state facts can drift **should** have:

1. **`docs/CURRENT.md`** — the only doc that states what is live now. Its machine-
   derivable facts (version/build/flags, read from source) live in a **generated**
   zone (`<!-- BEGIN/END GENERATED -->`); judgment/external facts are hand-
   maintained with `verify:` commands + an `as_of:` date.
2. **A generator** (`scripts/current/generate.mjs`) that renders the generated zone
   from source constants — clone of the `check:contract` policy-vs-generated pattern.
3. **`pnpm check:current`** in the definition-of-done gate (`.claude/test-config.json`
   `commands[]`), doing three things **offline** (safe in the Stop hook):
   - **snapshot** — FAIL if the committed generated zone ≠ a fresh render (so a
     version bump / flag flip that forgot `current:generate` fails the stop);
   - **one-home guard** — FAIL if an auto-injected doc (`CLAUDE.md`, `AGENTS.md`,
     `.claude/rules/*`) restates a product-state fact `CURRENT` owns (add
     `<!-- current-ok -->` for genuine history);
   - **TTL** — WARN when the hand-maintained zone's `as_of` is older than N days.
4. **Lifecycle frontmatter** (`status: CURRENT | CONTRACT | ADR | WORKING | SHIPPED |
   HISTORICAL | SUPERSEDED | DRAFT`) on agent-opened docs, and a `docs/README.md`
   trust ladder (L0 live → L1 CURRENT → L2 factory → L3 artifacts).

## Why wired, not convention

Per the `lq` lesson (a delegated rule gated on "the model remembers" trends to 0%):
`check:current` is a **deterministic trigger + machine-checkable artifact** the Stop
hook verifies, and `@docs/CURRENT.md` is auto-injected — agents *receive* the truth
and are *blocked* from restating stale facts. Don't downgrade this to a prose nudge.
