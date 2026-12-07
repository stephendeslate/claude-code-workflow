# L3 factory — Glassbox scoping & honesty rules

> Canonical source for "which lane" and "what I'm allowed to claim." Stage contracts cite this;
> they don't restate it. Read at FRAME (stage 1).

## Scope trigger (which lane)

- **Full Loop** (all 9 stages) when a change touches **payments / auth / availability / RLS /
  migrations**.
- **Fast lane** otherwise: GROUND → FRAME → edit → VERIFY → REVIEW → SHIP. RED/GREEN are **N/A**
  for docs/config with no behavioral code.
- **Declare the lane per change.** Don't perform ceremony you didn't do.

## Honest-scoping rules (what you may and may not claim)

- **No velocity claim.** The Loop buys correctness & traceability only — never speed.
- **The gate is local** (`runOnStop` Stop hook). CI is billing-blocked — **never imply green CI.**
- **Review independence = independent _context_, same model family** — mitigated, not eliminated.
  Say "fresh eyes," not "a different person." `panel-review` is cross-family but a *screen*, not a
  replacement for the `reviewer` agent on critical paths.
- **Artifacts are shown, not re-runnable** (repos are private) — trust attaches to captured
  evidence in the write-up, not clone-and-run.
- **Per-example honesty:** state which stages actually fired for a given change; never imply
  uniform ceremony.

## Provenance

Codifies ADR-0001 (adopt Glassbox, retire CED). This workspace is the user-level expansion of the
CLAUDE.md summary; the summary stays in CLAUDE.md for glanceability.
