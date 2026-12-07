#!/usr/bin/env bash
# Global EAS cloud-build backstop — fires as a PreToolUse(Bash) hook for EVERY
# Claude Code session, regardless of which dir/worktree it launched in.
#
# Why this exists (set 2026-06-17): the project-level guard
# (pocketplur/.claude/hooks/eas-build-guard.sh) only loads when a session starts
# in a dir that HAS .claude/settings.json. A session launched in a worktree
# WITHOUT a .claude/ (e.g. a bare sim worktree) loads NO project hooks, so the
# guard never fires — and a billed pay-as-you-go cloud `eas build` slipped
# through. User rule: pocketplur EAS builds must be LOCAL (free); cloud is off
# the table ("I can afford many local builds. I can't afford cloud."). This
# backstop is self-contained (no $CLAUDE_PROJECT_DIR dependency) so it can't be
# bypassed by launch location.
#
# Allow:  any `eas build ... --local`  OR  a command prefixed CLAUDE_EAS_CLOUD_OK=1.
# Block:  any other real `eas build` (not build:list/view/version/configure/run/cancel).
# Exit 0 = allow, Exit 2 = block (stderr surfaced to the assistant).
set -uo pipefail

input=$(cat)
command=$(printf '%s' "$input" | jq -r '.tool_input.command // ""' 2>/dev/null)
[[ -z "$command" ]] && exit 0

# Only real `eas build` (with space/eol after `build`), not `eas build:<sub>`.
if ! [[ "$command" =~ (^|[[:space:]])eas[[:space:]]+build([[:space:]]|$) ]]; then exit 0; fi
if [[ "$command" =~ eas[[:space:]]+build: ]]; then exit 0; fi

# --local anywhere → free local build → allow.
if [[ "$command" =~ (^|[[:space:]])--local([[:space:]]|$) ]]; then exit 0; fi
# Explicit, deliberate approval token in the command text → allow.
if [[ "$command" =~ CLAUDE_EAS_CLOUD_OK=1 ]]; then exit 0; fi

cat >&2 <<'EOF'
EAS-CLOUD-BLOCK (global backstop): cloud EAS build blocked — builds must be LOCAL.
Cloud builds are billed pay-as-you-go; local builds compile on this Mac for free.

  Local (free):
    eas build --platform ios --profile production --local

  Cloud, only with explicit approval — prefix the command:
    CLAUDE_EAS_CLOUD_OK=1 eas build --platform ios --profile production
EOF
exit 2
