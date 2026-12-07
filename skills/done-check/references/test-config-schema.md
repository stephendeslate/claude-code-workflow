# L3 factory — test-config.json schema + bootstrap

> Canonical home for the definition-of-done schema. Stage contracts cite this; they don't restate it.

## Bootstrap template (when a project has none)

File lives at `.claude/test-config.json`:

```json
{
  "gates": {
    "fast": [
      { "name": "typecheck", "command": "pnpm typecheck", "enforcement": "block" },
      { "name": "lint", "command": "pnpm lint", "enforcement": "block" },
      { "name": "test", "command": "pnpm test", "enforcement": "block" },
      { "name": "build", "command": "pnpm build", "enforcement": "block" }
    ],
    "production": [
      { "name": "e2e", "command": "pnpm test:e2e", "enforcement": "block", "trigger": "criticalPathsTouched" }
    ]
  },
  "envFile": ".env.local",
  "criticalPaths": ["**/payment*", "**/auth/**", "**/migrations/**", "**/webhooks/**"],
  "runOnStop": false,
  "description": "What 'done' means. See ~/dotfiles/docs/production-grade-standard.md"
}
```

Set `runOnStop: true` once you trust the suite enough to gate Stop hooks on it.

## Schema semantics

- **New schema** — `gates.fast[]` always run; `gates.production[]` run only when their `trigger` is
  `"always"`, or `"criticalPathsTouched"` and this session edited a file matching `criticalPaths`.
- **Legacy schema** — a flat `commands[]` of strings, run in sequence.
- **`enforcement`** — `block` (a failure BLOCKS done) vs `warn` (records a warning, doesn't block).
- **`needsEnv: true`** — source `envFile` first: `set -a; . <envFile>; set +a; <command>`.
- **Order** — typecheck → lint → test → build by default (cheap→slow; earlier failures cascade).
- **`runner`** (optional, 2026-09-12) — ONE command that executes the resolved list somewhere else
  (client-app: `bash scripts/evo/gate.sh`, on evo). The hook still resolves tiers/triggers here, then
  runs the runner once with the resolved commands in `CLAUDE_GATE_COMMANDS` (one per line); the
  runner's exit code is the verdict. `runnerTimeout` (seconds, default 1800) caps the whole run.
  `/done-check` should honour it the same way: when `runner` is set, run it instead of iterating the
  list — unless `CLAUDE_GATE_LOCAL=1`, which runs the list on this machine. The list itself stays in
  `commands`/`gates` so scorecards (`production-grade-report`, `pg-static-check`) keep reading it.

## Companion

`before-done.py` (Stop hook) runs this same gate automatically when `runOnStop: true` — belt-and-
braces. The full standard: `~/dotfiles/docs/production-grade-standard.md`.
