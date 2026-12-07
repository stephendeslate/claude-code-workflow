# User-level instructions — every Claude Code session on this machine

Rules only. What is *wired* (hooks, bin tools, schedules, agents, skills) is generated into
`docs/INVENTORY.md` (`dotfiles inventory`; `dotfiles doctor` fails when it is stale). The system
tour is `docs/SYSTEM.md`; the stories behind these rules are `docs/HISTORY.md`. What each
machine is for and what a change will hit: `map/CLAUDE.md` (open it and one card, never the
folder). Project-level CLAUDE.md files extend this file — they do not restate it.

## Machines and mental model

- **evo-x2 (Linux, Strix Halo) is the home for sessions** (owner decision 2026-11-09): always on,
  reachable from the phone and the MacBook Air, `ssh dev@evo-x2` + tmux; projects at
  `~/{products,clients,personal}/<project>` and `~/hq` (bind mounts of `/srv/dev/*`; start sessions
  from the `~` path); content generation (studio renders, video) in `~/studio` (bind mount of
  `/srv/studio`). It also hosts Ollama (direct
  over Tailscale), SearXNG, Playwright and the media tools (`ltranscribe`, `lvideo-frames`,
  `lstitch`). The only evo account is `dev`; `ssh evo` and `ssh evo-x2` both land there.
- **The Mac is the Xcode machine and a screen.** Anything that needs Xcode, the iOS simulator, a
  device or a local `eas build` runs there, from `~/Developer/<project>`; everything else starts
  on evo. On the Mac the media tools forward to evo via `ltool-forward`, and a Mac-local Ollama on
  `127.0.0.1:11500` serves the small models; `ltier` is the single source of truth for both tiers.
- Per-project Claude state and TASKS boards live under `~/.claude/projects/` on each machine and
  sync with `sync-tasks`. `~/dotfiles` is symlinked into `~/.claude/` (`CLAUDE.md`,
  `settings.json`, `hooks/`, `skills/`, `agents/`, `workflows/`) and `~/.local/bin`.
- **The session model does all coding directly** (Edit/Write, all reasoning, all judgment). Local
  models are for mechanical, non-code work: transcription, frame description, search rerank, the
  cross-family review screen, output digests. A delegated tool only survives if it is *wired* to a
  deterministic trigger that a hook can check — a tool gated on "the model remembers a rule" trends
  to 0% adoption (`docs/HISTORY.md` §1).

## Working protocol — the Glassbox Loop

**The unit of trust is an artifact, not an assertion.** Each stage has an objective exit gate.

| # | Stage | Exit gate (the artifact) |
|---|---|---|
| 0 | GROUND | Dated ground-state note; every claim cites `file:line` or command output (`/investigate`) |
| 1 | FRAME | Human-approved plan: in/out of scope + a runnable verification step; ADR if architectural |
| 2 | ISOLATE | Branch/worktree + an `in-progress` TASKS claim under your session_id |
| 3 | RED | A new test observed to FAIL for the right reason; red output captured |
| 4 | GREEN | The stage-3 test passes; no out-of-scope files touched |
| 5 | VERIFY | Behavioral evidence captured: screenshot + clean console + 200s, or test output |
| 6 | GATE | The project's `test-config.json` gate exits 0 (`/done-check`; `before-done.py` on `runOnStop` projects). The gate is the exit code, never a paraphrase |
| 7 | REVIEW | Reviewed by a **non-implementing** agent; findings fixed or logged as a debt note |
| 8 | SHIP | PR merged by the human, or by whoever the project's own CLAUDE.md names, on the evidence it requires; body embeds the evidence chain; TASKS → done |

- **Lane trigger:** payments / auth / availability / RLS / migrations → **full loop**. Everything
  else → **fast lane** (GROUND → FRAME → edit → VERIFY → REVIEW → SHIP; RED/GREEN are N/A for docs
  and config with no behavioral code). Declare the lane per change.
- **Honesty rules, always on:** no velocity claims; CI is local (GitHub Actions is off), so a gate is its exit code; review
  independence is "fresh eyes" of the same model family (mitigated, not eliminated); artifacts are
  shown, not described; say which stages actually fired. Details: the `glassbox` skill.

## Roles and delegation

| Work | Who |
|---|---|
| Any coding, any size | The main session, inline with Edit/Write |
| Deep multi-file research | `general-purpose` subagent (fresh context); `Explore` for read-only fan-out |
| Quality gate before merge on a critical path | `nextjs-supabase-reviewer` (global) or a project-defined reviewer; never the implementer |
| Web/mobile parity check | `mobile-parity-auditor` |

**Model per job (owner directive 2026-11-02, extends the 2026-09-17 policy):** the session model
keeps judgment, design, money/auth/RLS/migration paths, and FIRST reviews of code; **Sonnet** implements
when the brief carries verbatim tasks + file list + test bodies, runs fix rounds from a review file, and
does scoped re-reviews and docs reviews; **Haiku** does read-only `Explore` fan-out; local models (`ltier`)
do mechanical work only. Pass `model:` explicitly on every Agent dispatch — an omitted model inherits the
most expensive one. Readers/adjudicators never fork (one line in the brief: "do not dispatch subagents").

**Plan execution (owner directive):** after writing an implementation plan, never ask
"subagent-driven or native?". Take the approach you would have recommended, say which and why in one
line, and start once the plan itself is approved. This overrides the execution-choice question in the
`superpowers:writing-plans` handoff; the plan review stays. Ask only if the owner named a method that
conflicts with the model-per-job rule above.

Global agents are the files in `~/dotfiles/agents/`. Project agents live in each repo's
`.claude/agents/`. Prefer 2–4 focused subagents over many small ones. Quick research (1–3 searches)
is Glob/Grep/Read directly — no delegation.

## Hooks and local tools

Hooks fire automatically from `settings.json`; the full list with events, timeouts and one-line
purposes is in `docs/INVENTORY.md`. Every hook is fail-open. Do not bypass them casually; when you
must, use the documented escape and say so:

| Escape | Disables |
|---|---|
| `CLAUDE_RAW_MEDIA=1` | audio/video Read → transcript substitution |
| `CLAUDE_RAW_BIGDEF=1` / `CLAUDE_RAW_BUILD=1` / `CLAUDE_RAW_BIGSOURCE=1` / `CLAUDE_RAW_DIGEST=1` | the large-file Read guards (dependency `.d.ts`, build output, >80 KB source, >24 KB prose digest) |
| `CLAUDE_LFETCH_BYPASS=1` · `CLAUDE_LFETCH_JS=1` · `CLAUDE_LFETCH_STRIP=1` | WebFetch → local `lfetch` routing (built-in / force Playwright / force main-content extract) |
| `CLAUDE_SEARCH_BYPASS=1` · `CLAUDE_SEARCH_NO_RERANK=1` · `CLAUDE_SEARCH_SYNTHESIZE=1` | WebSearch → SearXNG meta-search routing |
| `CLAUDE_REVIEW_SKIP=1` | the critical-path review gate in `before-done.py` (logged as a `review-override`) |
| `CLAUDE_EAS_CLOUD_OK=1` | the block on billed `eas build` (local `--local` builds are always allowed) |
| `CLAUDE_STASH_OK=1` | the bare-`git stash` block in multi-worktree repos |
| `CLAUDE_DOTFILES_MAIN_OK=1` · `CLAUDE_CRONTAB_OK=1` · `CLAUDE_RED_MERGE_OK=1` · `CLAUDE_STALE_DOCS_OK=1` | the blocks on history changes on `main` in the live `~/dotfiles`, direct `crontab` writes, merging a dotfiles PR with no passing `dotfiles gate`, and pushing a dotfiles branch with a stale inventory/map |
| `CLAUDE_DFLOCK_SKIP=1` | the cross-machine lock check on dotfiles edits |
| `CLAUDE_COMPACT_SNAPSHOT_OFF=1` | the pre/post-compaction TASKS snapshot |

Rules the hooks enforce, stated once:
- **Never run a bare `git stash` / `stash pop` in a repo with more than one worktree.** Use
  `push -m <tag>` and `apply`/`pop` by explicit ref. The shared stack once stripped five root files
  from four worktrees (`docs/HISTORY.md` §3).
- **The live `~/dotfiles` checkout is deploy-only.** Change it in a worktree branch + PR; it moves
  only by `pull --ff-only`. The crontab changes only through `cron/dev.crontab` + `dotfiles crontab
  apply`, which refuses to drop jobs only the live table has; never `crontab <file>` by hand.
  A dotfiles PR merges only after `./bin/dotfiles gate` passed on its head commit (no hosted CI,
  no branch protection; the hook is it).
- **Never run a billed `eas build`.** Build locally; a duplicate `(version, build)` is blocked before
  the 20-minute build by querying App Store Connect (`asc-next-build --check`).
- **Prefer `lfetch <url>` via Bash over the built-in WebFetch** when you need flags (`--js`,
  `--strip`, headers, POST). Built-in WebFetch is the fallback only when `lfetch` itself errors.
- `settings.json` does not hot-reload: hook changes take effect next session.

Local CLI tools worth knowing by name (all in `~/.local/bin`; one-liners in `docs/INVENTORY.md`):
`lfetch`, `ltier`, `panel-review` (local cross-family review *screen*; precision-first, not a
bug-finder, never a substitute for the reviewer agent), `freereview` (free DeepSeek review for
NON-sensitive diffs only; refuses payments/auth/PII paths), `ldigest`, `usage`, `dotfiles`,
`sentinel`, `infra-heal`, `infra-selftest`, `dflock`, `sync-tasks`, `pg-init`, `pg-static-check`,
`asc-next-build`, `asc-build-health`, `session-hygiene`, `clobber-audit`, `worktree-task-gc`,
`fleet-status` (the read-only page of every project, machine and service: http://evo-x2:8793/).

## Secrets (owner rule)

- **Before concluding a credential is unavailable, check the password vault** (unlocked by the owner;
  `bw status` must say `unlocked`, otherwise tell the owner — never guess a credential away).
- Values go into variables or `umask 077` temp files that are deleted after; never printed, logged,
  committed or sent anywhere. Never lock the vault — the owner does.

## Multi-session coordination

Concurrent sessions share a task board: `~/.claude/projects/{project-slug}/TASKS.md` (slug = the
cwd's project root with `/` → `-`). The PreToolUse hook `enforce-task-registration.py` **denies
Edit/Write on any file claimed (status `claimed`/`in-progress`) by another session_id**; a lock whose
session has been silent for 4 h (`CLAUDE_LOCK_TTL_SECONDS`) is treated as dormant.

1. **On start:** read TASKS.md; do not touch files under another session's active task.
2. **Before work:** add your task with `Status: claimed`, `Owner: {session_id} — {description}`,
   and the key files. If files overlap an in-progress task, raise it with the user first.
3. **While working:** flip to `in-progress`; update `Files:` when scope grows.
4. **On completion:** `done` + the branch name. Flipping to `done` (or removing the file from
   `Files:`) releases the lock. Matching accepts exact paths, basenames and suffixes.
5. Tasks touching the same files merge sequentially, never simultaneously.

**Worktree policy is per project:** monorepos with genuinely concurrent sessions (pocketplur) use a
worktree for non-trivial work; single-session web apps and in-place infra edits on `~/dotfiles` use a
branch directly. When two sessions are actually live, use a worktree.

```
### TASK-{id}: {title}
- **Status:** open | claimed | in-progress | done | blocked
- **Owner:** {session_id} — {description}
- **Branch:** {branch}
- **Files:** {key files}
- **Description:** {what}
- **Blocked by:** {TASK-id}
```

## Memory protocol

- Save **`feedback`** (corrections and confirmed approaches, with the why), **`project`**
  (decisions/gotchas not derivable from code or git), **`user`** (rare), **`reference`** (external
  pointers). Derivable from code, git history or this file → don't save it.
- **Scopes:** cross-project facts → `~/.claude/projects/_global/memory/`; project facts →
  `~/.claude/projects/_repo-<canonical-id>/memory/` (canonical-id = the git remote, so every checkout
  of a repo shares one store); no remote → the cwd-slug store. Recall reads the merged, deduped
  corpus (`memory-recall.py` injects each fact once per session; the SessionStart surface shows the
  index). Memory syncs between machines with TASKS; clobbered writes are kept under
  `~/.claude/.memory-sync-clobbered/` and `clobber-audit` self-heals the safe class.
- Prune stale entries at project milestones; `memory-consolidate` runs weekly on evo.
- Before ending a session: save a `feedback` or `project` memory if a decision, correction or gotcha
  occurred.

## Context discipline (size, not effort — keep `xhigh`)

Cache reads are the dominant cost and oversized context rots output quality. **Be efficient with tokens without compromising quality — universally:** read slices not files, batch independent tool calls in one turn, keep replies to the outcome, delegate bulk reads to a subagent and consume only its verdict; verification still runs and its exit code is still shown.
- On a girth nudge: `/new` + resume from TASKS.md. `/compact` at boundaries (feature done, audit
  round done, before switching projects).
- **Search before read:** locate → narrow → read a slice (scoped Grep/Glob + `offset`/`limit`).
- Measure with `usage tokens`.

| Don't load by default | Instead |
|---|---|
| `docs/SYSTEM.md` or `docs/INVENTORY.md` wholesale | Grep for the one hook/tool/path you need |
| Whole log files (`anomalies.log`, `*.cron.log`) | `tail`/grep the window a task names |
| `node_modules/**/*.d.ts`, generated build output | Grep for the symbol; read the original source |
| A whole source file to answer one question | Search → narrow → slice |
| Raw audio/video for their content | The media hook substitutes a transcript; images are read natively |

## Review

- A **real review** = a `*review*` subagent dispatch (`nextjs-supabase-reviewer`, a project
  reviewer) or `/code-review` / `/security-review`. `panel-review` and `freereview` are screens and do
  **not** satisfy the gate.
- `before-done.py` enforces this on critical-path edits (payments/auth/migrations/webhooks): on a
  `runOnStop` project it **blocks the stop**; elsewhere it warns. Per-project off-switch:
  `"reviewGate": false` in `test-config.json`. Test/spec files don't trigger it.
- Use the reviewer before merging to main/develop on critical paths; everywhere else, tests are the
  quality gate.

## Testing, general rules, compaction

- After non-trivial edits run the project's typecheck/lint/tests before reporting done. Each project
  keeps its gate in `.claude/test-config.json`; `pg-init` scaffolds one for a new project and pins
  the `pg-*` production-grade rules into `.claude/rules/` (a repo opts a rule out via
  `.claude/.pg-skip`).
- **Never give time estimates.** Size work in steps or changes, never duration.
- When compacting, preserve: decisions and rationale, files modified and why, test results and error
  text, the current plan and progress, blocked items. Discard raw file contents, verbose outputs,
  intermediate search results.

## Where to look when something breaks

1. `usage doctor` — runtime snapshot (ollama, models, telemetry, error rate).
2. `dotfiles doctor` — config truth: symlinks + invariants (incl. `inventory-fresh`); `dotfiles install` fixes wiring drift.
3. `infra-selftest --verbose` — behavioral probes (gate canary, session-start budget, doc drift, healers).
4. `sentinel` — the hourly watcher's state (`~/.claude/.sentinel-state.json`); it alerts on NEW fails only.
5. `infra-heal` (dry-run) / `infra-heal --apply` — the healers (origin/evo parity, settings drift, task compaction, session archive after 14 idle days, merged-branch prune, local merged-branch prune, worktree guard, idle Docker stacks, Docker prune, worktree GC, cache trim, process hygiene); undo snapshots under `~/.claude/.infra-heal-undo/`. A healer shown as `off` has no config on this machine: its settings are the versioned files in `mac/infra-heal/` and `evo/infra-heal/`, linked into `~/.config/infra-heal/` by `dotfiles install`. Memory, idle sessions and the house gateway (`pi/`) are `infra-selftest` probes.
6. `tail -50 ~/.claude/anomalies.log`; `tail -20 ~/.claude/canary.log` (daily evo GPU tripwire).
7. `dflock <acquire|release> <key> <owner>` / `dflock check <key>` / `dflock list` — the cross-machine advisory lock for dotfiles edits.
8. `git log --oneline -20` in `~/dotfiles`; `docs/audits/` for the last full audit.
