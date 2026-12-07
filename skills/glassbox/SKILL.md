---
name: glassbox
description: The Glassbox Loop working protocol — the per-stage exit gates (GROUND, FRAME, ISOLATE, RED, GREEN, VERIFY, GATE, REVIEW, SHIP) and the fast-lane vs full-loop scoping rules. Use when starting a non-trivial change and you need to declare the lane and the artifact each stage must produce.
---

# Glassbox Loop

**Thesis: the unit of trust is an artifact, not an assertion.** Each stage has an objective
exit gate + a concrete artifact. Stage N's output is stage N+1's input. Read
`references/scoping.md` at FRAME to decide fast-lane vs full-loop and for the honesty rules.
(The nine per-stage CONTEXT.md files were pruned 2026-11-02 — zero loads in 90 days; the
table below is the contract.)

## Stage progression (exit gate = the artifact)

| # | Stage | Exit gate (artifact) |
|---|---|---|
| 0 | `0-ground` | Dated ground-state note; every claim cites `file:line` / command output |
| 1 | `1-frame` | Human-approved plan (in/out scope + runnable verification); ADR if architectural |
| 2 | `2-isolate` | Branch/worktree + `in-progress` TASKS claim under your session_id |
| 3 | `3-red` | A new test observed to FAIL for the right reason; red output captured |
| 4 | `4-green` | Stage-3 test passes; no out-of-scope files touched |
| 5 | `5-verify` | Behavioral evidence (screenshot + clean console + 200s, or test output) |
| 6 | `6-gate` | Ordered `test-config.json` gate exits 0 (`before-done.py`) — the actual exit code |
| 7 | `7-review` | Reviewed by a non-implementing agent; findings fixed or logged as debt-ADR |
| 8 | `8-ship` | PR merged by the human, or by whoever the project's own CLAUDE.md names, on the evidence it requires; body embeds the evidence chain; TASKS → done |

**Fast lane** (non-critical change): GROUND→FRAME→edit→VERIFY→REVIEW→SHIP; RED/GREEN are N/A for
docs/config with no behavioral code. **Declare which lane per change.** See `references/scoping.md`.
