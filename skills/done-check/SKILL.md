---
name: done-check
description: Run the current project's `.claude/test-config.json` commands and report pass/fail with real exit codes. Use BEFORE declaring a task done so the workspace's definition of done is verified, not just claimed. Works on any project that has a `.claude/test-config.json`.
allowed-tools: Bash, Read
---

## Current context (pre-injected)

- Test config:
!`f=$(find . -maxdepth 4 -name test-config.json -path '*/.claude/*' 2>/dev/null | head -1); if [ -n "$f" ]; then echo "Found: $f"; cat "$f"; else echo "(no .claude/test-config.json found walking up from $(pwd))"; fi`
- Branch / status:
!`git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "(no git)"`; `git status --short 2>/dev/null | head -20`

# done-check — the final definition-of-done gate

1. **No config found** → say so and stop. This skill consumes a `test-config.json`; it does not invent one (`pg-init` scaffolds).
2. **Resolve the command set** from the config above (schema: `references/test-config-schema.md`):
   tiered `gates.fast[] / gates.block[] / gates.production[]` (run fast → block → production; a
   `production` gate runs only when its trigger — e.g. `criticalPathsTouched` — holds), or legacy
   `commands{}` / `testCommand` (run all). Source any `needsEnv` the config names before running.
3. **Run in order; STOP on the first failing `block`/`production` command.** Capture the exit code of
   the command itself (`out=$(cmd); rc=$?`), never of a trailing `tail`/`echo`.
4. **Report** exactly one of:
   - `DONE: all N passed` — list each command with its exit code.
   - `BLOCKED: <cmd> failed (exit <rc>)` — paste the failing output's tail verbatim.

**Discipline:** never paraphrase "tests pass". You ran them in THIS session and read the exit codes,
or you cannot claim done. The `before-done.py` Stop hook runs the same gate automatically only on
projects with `"runOnStop": true`; everywhere else this skill is the gate.
