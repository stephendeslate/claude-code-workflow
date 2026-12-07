# HISTORY — narrative moved out of CLAUDE.md on 2026-11-02

These passages were load-bearing lessons when written and are kept verbatim as history. CLAUDE.md now holds rules only (it was 46 KB ≈ 11.5k tokens per session, ~60% narrative). Nothing here is a current instruction; where a lesson is still a rule, CLAUDE.md states the rule in one line and this file holds the story.

---

## 1. Why no `lq` bridge (2026-04 → 2026-05-07; forensic re-read 2026-07-03)


Tried 2026-04 → 2026-05, killed 2026-05-07. **The original "cognitive overhead / built-but-not-used" rationale was wrong** (post-hoc, unmeasured). A 2026-07-03 forensic re-investigation (git history + telemetry + 751 surviving transcripts) found the real, structural cause: **`lq` was never WIRED to a trigger.** The token "lq" appears in `settings.json` nowhere in git history — no hook, ever; its only "trigger" was a CLAUDE.md prose rule the model had to *remember*. Lifespan was 45 hours. The "14-day telemetry audit" is a **mislabel** — that era's `telemetry.py` had no command-text column, so it literally could not see `lq`; the 0% was **structurally predetermined by having no trigger**, not a measured verdict on local delegation.

**The load-bearing lesson:** a delegated tool gated on "the model remembers a rule" trends to **0% adoption**. Wire it — a deterministic trigger + a machine-detectable artifact a hook checks — or it dies like `lq`. This is exactly why the 2026-07 local-model layer *works*: `panel-review` routes off changed paths + emits a `reviewer:<type>` marker `before-done.py` verifies; `ldigest` is invoked at the call site, not by memory. So `lq`'s death is evidence **FOR** proper wiring, not against local delegation.

**What still stands:** code generation is reasoning → do it on Opus (always correct). `lq` stays a dormant ad-hoc tool; don't reinstate a routing *rule* on a prose nudge — if a future workload is genuinely mechanical, wire a real trigger.

---

## 2. Glassbox hardening v1 (2026-06-01)


Workflow-infra changes from the dev-workflow audit (spec: `~/dotfiles/docs/superpowers/archive/specs/2026-06-01-glassbox-hardening-v1-design.md`). Philosophy: **observability-first, soft enforcement** — make drift visible and nudge, don't hard-block.

- **Telemetry now records `outcome` (success/error/deny) + `detail` (skill name / subagent type).** PreToolUse denials (`enforce-task-registration`, `wrong-machine`) and local media tools (`ltranscribe`/`lvideo-frames`/`lstitch`) now write rows too. The "0% error rate" was a blind floor (PostToolUse + success-only); it's now closer to reality, but still **"recorded", not "occurred"** — a crashed process can miss its row.
- **Stale-lock TTL:** `enforce-task-registration` no longer blocks on a lock whose owning session has been silent past `CLAUDE_LOCK_TTL_SECONDS` (default 4h) — it allows + prints a "dormant session" note. Fixes the dead-session-blocks-live-session footgun.
- **Cross-machine sync failures are surfaced, not silent:** `session-start.py` detects a failed `sync-tasks` (e.g. Mac unreachable), writes a `TASKS-SYNC-FAIL` line to `anomalies.log`, and `notify-send`s after ≥2 consecutive failures (`CLAUDE_TASKS_SYNC_NOTIFY_AT`).
- **Accepted limits:** (#7) review independence is **mitigated** by `panel-review` (cross-family) but the residual same-provider/weaker-model gap is accepted. (#8) mobile/device VERIFY can't run on this Linux box → land a `device-verified: <feature> @ <iOS/device> <PASS|FAIL>` marker + screenshot in the record, and pull post-release health via the **expo MCP** (`testflight_crashes`/`testflight_feedback`) + `eas-update-insights`. Mac-offload Maestro deferred (depends on the Mac link).
- **Skills-bypass: measure first.** Telemetry now captures skill identity; revisit enforce-vs-prune of the unused skills (`done-check`/`verify`/`code-review`/`test-driven-development`/`requesting-code-review`) after a week of real data.

---

## 3. The shared-stash incident and the worktree-guard healer (pocketplur, 2026-07-17 → 2026-09-07)

- **PreToolUse on `Bash`** → `shared-stash-guard.py`. Blocks a bare `git stash` op in a repo whose stash stack is SHARED by more than one worktree. **The rule already existed in this file** — "never use bare `git stash` / `git stash pop`" — and was not followed: pocketplur carried a stash created 2026-07-17 whose ENTIRE content was five deletions of files current on main (`RPC_CONTRACT.md`, `SCHEMA_CONTRACT.md`, `SCHEMA_CONTRACT_CHANGELOG.md`, `SUBMISSION_RUNBOOK.md`, `pnpm-lock.yaml`), against six worktrees sharing one stack. `git stash apply` does not consume the entry, so it fired at least four times, each time also stripping `node_modules`. Fires ONLY when the repo has >1 worktree; allows every read (`list`/`show`), `push -m <tag>`, and `apply`/`pop`/`drop` **by explicit SHA or ref** — it blocks only the ambiguous forms resolving to `stash@{0}`. Escape: `CLAUDE_STASH_OK=1`. Fail-open.

9. `infra-heal` — autonomous, reversible healer registry wired into `sentinel` (healers: `origin-parity`, `evo-parity`, `settings-drift`, `tasks-compact`, `merged-branch-prune`, `worktree-guard`). `origin-parity` (runs first, both machines) fast-forwards local `main` when it's cleanly behind `origin/main` — closing the gap that evo-parity only synced local↔evo, so nothing pulled origin→local after a GitHub PR merge (local + evo could silently lag origin). It only acts on a clean fast-forward (never a dirty checkout or a diverged branch) and is reversible (moves the branch ref back on undo). Each healer detect/heal/verify cycles; failed heals auto-undo from a timestamped backup under `~/.claude/.infra-heal-undo/`. Run bare `infra-heal` (no args = dry-run) to see what it would fix; `--apply` to heal (there is no `--dry-run`/`--run` flag). The `tasks-compact` healer hourly moves terminal (done/stale) tasks off each `~/.claude/projects/*/TASKS.md` into a sibling `TASKS-archive.md` (keeping the most-recent inline) and releases stale claims — an mtime quiet-guard skips any board edited in the last ~30 min so a live session is never clobbered. The manual per-repo entry point (`worktree-task-gc`, also does merged-worktree pruning) shares the same logic. The **`worktree-guard`** healer restores a protected repo-root file that is deleted-but-UNSTAGED in any worktree — the residue a poisoned stash leaves behind. `shared-stash-guard.py` stops the next firing; this repairs what one already broke, and the two are not substitutes: measured 2026-09-07, weeks after that stash was dropped and garbage-collected, FOUR of pocketplur's five worktrees still sat with those files missing. A vanished `pnpm-lock.yaml` had left `node_modules` half-wired, so `tsc` reported 535 mobile + 675 web errors that read as code defects, and `SCHEMA_CONTRACT.md` — which the project CLAUDE.md auto-loads as a contract — was simply absent from four trees with no session noticing. Damage lands where nobody is looking, and an idle worktree never reports it. NARROW: unstaged deletions only (a STAGED `git rm` is intent and is never touched), only files on the protect list, and **opt-in per repo** via `~/.config/infra-heal/worktree-guard.json`; lockfiles are protected implicitly in every listed repo because a lockfile deleted-but-unstaged is never work in progress. **That config and `branch-prune.json` are machine-local and untracked** — absent, the healer is silently inert BY DESIGN (opt-in), so the schema is recorded here to stay reproducible: `{"protect": {"<repo abs path>": ["<root file>", ...]}}` for worktree-guard, `{"repos": ["<repo abs path>"]}` for branch-prune.

---

## 4. dflock CLI corrections (2026-08-20, 2026-08-26)

10. `dflock <acquire|release|check|list>` — cross-machine advisory lock for shared infra (dotfiles edits). **`acquire` and `release` BOTH take `<key> <owner>`** (`acquire` also accepts `--ttl`); `check` takes `<key>`; `list` takes none. (Corrected 2026-08-26 — this line said `check`/`release` take the key. `release <key>` exits non-zero with `the following arguments are required: owner`, so a session that followed it left the lock **HELD** until the TTL expired, blocking the next session for up to 4h. Corrected 2026-08-20 — it previously read `<lock|unlock|status>`, none of which are real subcommands.) Runs on evo (atomic `mkdir`); the Mac reaches it over ssh. TTL-based staleness (default 4h) covers crashed-session cases. Used by `enforce-task-registration` for cross-machine coordination.

---

## 5. Pocketplur infra-gap hooks (2026-07-17)

#### Pocketplur infra-gap hooks (2026-07-17)

Added after the 14-day pocketplur audit (spec+plan: `docs/superpowers/archive/specs/2026-07-17-pocketplur-infra-gaps-design.md`, `docs/superpowers/archive/plans/2026-07-17-pocketplur-infra-gaps.md`). All fail-open, escape-hatched; asserted by the `pocketplur-gap-hooks-wired` doctor invariant.

- **PostToolUseFailure + StopFailure hooks** → `telemetry.py` (same script as the PostToolUse row). Closes the **"success-only" telemetry blind floor**: Claude Code fires `PostToolUseFailure` when a Bash/build/test exits non-zero and `StopFailure` on a turn-ending API error; neither was wired, so `telemetry.py` logged ~everything as success. Now both write `outcome='error'` rows (StopFailure carries the error type in `detail`). The Bash classifier also gained `deps:install`/`deps:pod`.
- **PreToolUse on `Read` for oversized first-party source** → `read-bigsource-guard.py`. Denies an unbounded Read of a >~80 KB source file (`.ts/.tsx/.py/.swift/…`, NOT `node_modules`/build dirs/`.d.ts` — those have their own guards) with a Grep/offset nudge + head. Targets the `mesh-coordinator.ts`-at-153 KB read pattern. **Escape:** `CLAUDE_RAW_BIGSOURCE=1`; threshold `CLAUDE_BIGSOURCE_MIN_BYTES`.
- **PreToolUse on `Read` for large prose/log files** → `read-digest-rewrite.py`. For an unbounded Read of a prose/log/markdown file over ~24 KB, substitutes a digest (summary via evo's local model + outline + verbatim error/verdict lines + head) and tells you to re-Read the exact slice with offset/limit. Files over ~120 KB pass through untouched (the model call blew its 75 s timeout on those). **Escapes:** `CLAUDE_RAW_DIGEST=1`; tunables `CLAUDE_DIGEST_TIMEOUT`, `CLAUDE_DIGEST_MIN_BYTES`, `CLAUDE_DIGEST_HARD_PASS_CHARS`. Fail-open: evo down → raw Read.
- **PostToolUse on `Edit`/`Write`/`MultiEdit`** → `edit-file-girth-nudge.py`. Non-blocking stderr nudge (debounced per session+file) when an edited source file crosses a split threshold (`CLAUDE_EDIT_SPLIT_LINES`, default 1500) — the write-side counterpart flagging the file-too-big smell. **Escape:** `CLAUDE_EDIT_SPLIT_OFF=1`.
- **PreCompact → `precompact-snapshot.py`; PostCompact + SessionStart(`compact`) → `postcompact-restore.py`.** Lossless compaction: Claude Code already auto-compacts, but lossily. PreCompact snapshots the active TASKS claim + branch + build number to `~/.claude/.compact-snapshot/<session>.md`; PostCompact/SessionStart(compact) re-inject it as `additionalContext` and consume the sidecar. Does NOT change *when* compaction fires. Pure logic in `lib/compact_snapshot_lib.py`. **Escape:** `CLAUDE_COMPACT_SNAPSHOT_OFF=1`.
- **PostToolUse on `Bash` (async) → `rally-fieldtest-trigger.py`.** Fires the two-phone BLE/UWB capture harness on a build/install: the trigger is dumb, the gate (rally change + ≥2 paired iPhones, via `lib/rally_fieldtest_lib.py`) lives in `rally-fieldtest auto`. Streams both phones' `idevicesyslog` (tagged by device) + a checklist into `<repo>/.claude/fieldtests/build-<n>-*` — the diffable artifact the BLE loop lacked. CLI: `rally-fieldtest {auto|start|stop|status}`. **Escape:** `RALLY_FIELDTEST_OFF=1`; TTL `RALLY_FIELDTEST_TTL`.
- **PostToolUse on `Bash` (asyncRewake) → `asc-build-health-trigger.py`.** After `eas build`/`eas submit`, runs `asc-build-health` and wakes Claude with a TestFlight health summary (build state + install/crash/session/feedback counts from ASC `betaBuildUsages`), with a durable `~/.claude/.asc-health/<app>.md` backstop. Deterministically pulls device health into the loop (the Expo device-health MCP fired 0× in 14 days). Reuses `lib/asc_client.mjs` (shared with `asc-next-build`). Rate-limited per session. **Escape:** `ASC_HEALTH_OFF=1`.

---

## 6. Hook-origin notes (dated parentheticals from the old hooks list)

- `webfetch-rewrite` / `websearch-rewrite` were set 2026-05-07 per the user's direction "always use my local web fetch" and to be strictly broader than built-in WebSearch.
- `read-build-artifact-guard` came from the 2026-07-02 infra audit (34.6 MB/7 d of ≥80 KB reads in one project; the worst a 38 MB Xcode manifest).
- `eas-build-version-guard` was built 2026-06-25 after a duplicate-build-number cycle on pocketplur (app.json said 134, ASC ceiling was 151).
- `memory-recall` (Persistent Memory v1 Tier 1b) shipped 2026-06-05; scopes (v2) and cross-machine sync followed the same month; the clobber-audit self-heal closed the 2026-06-09 sync gap.
- The 2026-11-02 audit found the SessionStart surface had been timing out since ~2026-09-13, recall re-injected the same facts every prompt (~2 M tokens in one session), and the image-rewrite hook had been inert for months; see docs/audits/2026-11-02-dotfiles-audit.md.
