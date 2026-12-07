# SYSTEM — how the Claude Code workflow infra fits together

Mac-first. What is *wired* is generated into [`INVENTORY.md`](INVENTORY.md) (`dotfiles inventory`);
the rules are in [`../CLAUDE.md`](../CLAUDE.md); the stories are in [`HISTORY.md`](HISTORY.md);
the evo media/ROCm material is in [`EVO_MEDIA_PIPELINE.md`](EVO_MEDIA_PIPELINE.md).

## Machines

| | Mac (primary) | evo-x2 (backup + local-model host) |
|---|---|---|
| Projects | `~/Developer/<project>` (Xcode work) | `~/{products,clients,personal}/<project>` (session home; bind mounts of `/srv/dev/*`); content generation in `~/studio` (= `/srv/studio`) |
| Claude state | `~/.claude/projects/<slug>/` (TASKS.md, memory, transcripts) | same shape under `/home/dev/.claude/` |
| Ollama | `com.sjdlabs.ollama-mac` (launchd) on `127.0.0.1:11500` — small models | `0.0.0.0:11434`, reached as `100.64.0.10:11434` over Tailscale — big models |
| Reach | — | `ssh dev@evo-x2`; Tailscale FQDN `evo-x2` |
| Schedules | launchd (`launchd/`, `mac/`) | cron (`cron/dev.crontab` is a true mirror; install additively) |

`ltier status` verifies both tiers (and refuses a non-Ollama listener on 11500). The media tools
(`ltranscribe`, `lvideo-frames`, `lstitch`) and `lfetch` are forwarded from the Mac to evo by
`ltool-forward`; `wrong-machine.py` blocks commands that need the other platform.

## Wiring

`dotfiles install` symlinks `~/.claude/{CLAUDE.md,settings.json,hooks,skills,agents,workflows}`,
`~/.tmux.conf` and every `bin/*` tool into `~/.local/bin` (machine-aware: `lib/dotfiles_lib.py`
holds the MAC_ONLY / DEV_ONLY / FORWARDED / SYSTEM_PATH sets), and copies the launchd plists into
`~/Library/LaunchAgents`. `dotfiles doctor` checks the links plus ~30 invariants (hooks wired,
inventory fresh, memory embed round-trip, evo reachable, sentinel scheduled with a PATH, backup
restorable, …). Hooks are Python/bash scripts in `hooks/`, wired in `settings.json`, all fail-open;
`hooks/hooklib.py` is the one place the hook stdin/stdout protocol lives. Settings don't hot-reload.

## The loop a session runs through

1. **SessionStart** → `session-start.py` surfaces the workspace (project artifacts, path-scoped rules,
   TASKS state for you vs other sessions, the memory index, clobber-audit verdict, selftest
   findings) and pins `pg-*` rules / scaffolds a gate via `pg_init_lib`. Budget: < 4 s (probe
   `session-start-budget`).
2. **UserPromptSubmit** → `memory-recall.py` embeds the prompt (nomic-embed-text on evo) and injects
   the top-K facts from the merged scope stores — each fact once per session; `/compact` resets.
3. **PreToolUse** → the read guards (bigdef / build-artifact / bigsource / digest / media), the
   WebFetch→`lfetch` and WebSearch→SearXNG rewrites, the task-lock (`enforce-task-registration.py`
   + `dflock` across machines), and the Bash guards (wrong-machine, EAS cloud/version, stash,
   gate-skip). Denies are recorded in telemetry.
4. **PostToolUse** → `telemetry.py` (one writer: `usage_log.py` → `~/.claude/usage.db`),
   `anomaly-alert.py`, the edit-size nudge, and the post-build ASC/rally triggers.
5. **Stop** → `before-done.py` (the gate + critical-path review check on `runOnStop` projects),
   `push-tasks-on-stop.py` (TASKS + memory to the other machine), the session-girth nudge.
6. **Pre/PostCompact** → lossless TASKS/branch/build snapshot across compaction.

## Watchers and healers

- `sentinel` (hourly: launchd on the Mac, cron on evo) runs doctor + clobber-audit (+ the evo storage
  audit) and desktop-notifies on NEW fails only; it first runs `infra-heal --apply`.
- `infra-heal` healers: origin-parity, evo-parity, settings-drift, tasks-compact, merged-branch-prune, local-branch-prune
  (opt-in per repo via `~/.config/infra-heal/branch-prune.json`), session-archive (transcripts idle
  > 14 d → `~/.claude/backups/sessions/<stamp>.tgz`, undo re-extracts), worktree-guard (opt-in via
  `~/.config/infra-heal/worktree-guard.json`). Each is detect→heal→verify with an undo snapshot
  under `~/.claude/.infra-heal-undo/` (30-day retention).
- Hygiene healers (2026-11-09, extended the next day): `docker-idle-stacks` (the pooler's own
  connections in `_supabase` are not clients), `docker-prune` (dangling images; on evo also
  re-pullable images unused for 60 days), `worktree-gc` (a worktree is renamed aside, deregistered,
  then deleted detached — `lib/worktree_remove.py` — so a time limit cannot leave one half-deleted;
  `worktree-task-gc` removes the same way), `cache-trim` (files, or whole child folders
  with `unit: dir`), `proc-hygiene` (SIGTERM to a daemon named by exact basename that is over a
  memory limit or holding unreaped children — never a session, shell, database or runtime).
  Per-machine settings are versioned in `mac/infra-heal/` and `evo/infra-heal/` and linked into
  `~/.config/infra-heal/` by `dotfiles install`; a healer with no config reports `off`, not healthy.
- `infra-selftest` probes `memory` (free memory, zombie piles), `idle-sessions` (live Claude sessions
  by time since their own transcript was written — reported, never ended) and `pi-gateway` (evo's
  outside view of the house gateway). The Pi repairs itself: `pi/gateway-watchdog.sh`, every 5 min.
- `gateway-alert` (evo, every 5 min): one Taildrop notice to the phone when the house gateway is down,
  off the tailnet or degraded for two checks running, one when it is back; undelivered notices retry.
- `infra-selftest` (daily on evo, on-demand here): gate canary, session-start budget, doc drift,
  command rot, telemetry live, hooks wired, conformance, healer round-trips.
- `sentinel-advisor` (evo, every 4 h): advisory local-model flags only, never acts.
- `fleet-status` (evo every 10 min, Mac every 15): a read-only page of every project, machine and
  service at http://evo-x2:8793/ (tailnet only). It shows what the watchers above already recorded
  and asks GitHub without fetching; it never heals or notifies.
- Daily on evo: `usage-backup`, `backup-memory`, `ltranscribe-canary` (GPU/kernel tripwire),
  `pocketplur-db-backup`; weekly `memory-consolidate`.

## Review

`panel-review` is the local cross-family **screen** (routes each review type to its bake-off
winner via `ltier`; emits `reviewer:<type>` telemetry markers). `freereview` is the free
cloud screen for non-sensitive diffs (fail-closed on payments/auth/PII paths). Neither satisfies
the gate — a `*review*` subagent or `/code-review` does (`hooks/review_routing.py`).

## Memory

Scoped stores under `~/.claude/projects/`: `_global/memory/` and `_repo-<canonical-id>/memory/`
(keyed by git remote). `MEMORY.md` is the index. Embeddings cache per store in `.embeddings.json`.
`sync-tasks` carries memory between machines with clobber protection
(`~/.claude/.memory-sync-clobbered/`); `backup-memory` pushes off-site nightly from evo;
`memory-restore` pulls it back. Tests: `hooks/tests/test_memory_*.py`.

## Troubleshooting

| Symptom | Look at |
|---|---|
| A hook "isn't firing" | `dotfiles doctor` (wired? executable?), then run the hook by hand with a JSON event on stdin; remember settings.json needs a new session |
| Telemetry shows nothing | `usage doctor`; `sqlite3 ~/.claude/usage.db "select max(ts) from tool_calls"`; the writer is `hooks/usage_log.py` |
| Sentinel reports a fail you can't reproduce | it runs under launchd with the PATH in its plist — `launchctl print gui/$(id -u)/com.sjdlabs.sentinel` |
| Session-start surface missing | `infra-selftest --verbose` → `session-start-budget` |
| Local model problems | `ltier status`; evo-side issues in `EVO_MEDIA_PIPELINE.md` |

Tests: `cd ~/dotfiles/hooks && python -m pytest tests -q` (needs pytest in a venv; ~1,000 tests).
