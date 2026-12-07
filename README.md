# claude-code-workflow

How I work with Claude Code: the rules, hooks, reviewers and checks that every session on my
machines runs with.

Claude writes much of the code in my projects, and much of this repo too. This is the part
that decides how that work is done and how it gets checked: what a session must do before it
can call something finished, when an independent reviewer has to look at a change, how
concurrent sessions avoid editing the same files, and which mistakes are now blocked by a hook
instead of left to memory.

## Where to start

| Read | Why |
|---|---|
| [`docs/HISTORY.md`](docs/HISTORY.md) | The incidents behind the rules: what went wrong, what was learned, what changed |
| [`CLAUDE.md`](CLAUDE.md) | The rules every session loads, including the staged working protocol and its exit gates |
| [`hooks/before-done.py`](hooks/before-done.py) | Runs a project's test gate when a session tries to stop, and requires an independent review on payments, auth and migration changes |
| [`hooks/enforce-task-registration.py`](hooks/enforce-task-registration.py) | Blocks a session from editing files another live session has claimed |
| [`hooks/shared-stash-guard.py`](hooks/shared-stash-guard.py) | Blocks the `git stash` use that once deleted files across several worktrees |
| [`docs/SYSTEM.md`](docs/SYSTEM.md) | How the pieces fit across two machines and the scheduled watchers |

## Layout

- `CLAUDE.md`: the rules (`AGENTS.md` points other agent tools to it)
- `settings.json`: which hook runs on which Claude Code event
- `hooks/`: the hooks, with their tests in `hooks/tests/`
- `agents/`: reviewer agents (a Next.js + Supabase pre-merge reviewer, a web/mobile parity auditor)
- `skills/`: the working protocol (`glassbox`), `investigate`, `done-check`, `audit-sweep`, `icm-architect`
- `templates/production-grade-rules/`: rules a project opts into for production work
- `workflows/`: a multi-agent audit workflow

## Tests

```bash
python3 -m venv .venv && .venv/bin/pip install pytest
cd hooks && ../.venv/bin/python -m pytest tests -q
```

## About this copy

This is a published copy of a private repository, without its history. Client names, people's
names and machine addresses have been replaced. The machine-specific command-line tools
(`bin/`, `lib/`) and their tests are not included, so some hooks call tools that are not here,
and some documents link to files that are not here.
