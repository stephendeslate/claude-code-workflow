#!/usr/bin/env bash
# Global ASC version/build guard — PreToolUse(Bash) hook for EVERY session.
#
# Why (set 2026-06-25): `eas build:list` only tracks CLOUD builds, so it misses
# local builds. A local `eas build` + `eas submit` at a build number that ASC
# already has (or under a marketing version already released/in-review) is
# rejected by App Store Connect AFTER a full ~20-min local build — a wasted
# cycle (hit on pocketplur 2026-06-25: app.json said build 134, ASC was at 151,
# and 1.2.0 was READY_FOR_SALE). This guard queries ASC (the only source of
# truth) BEFORE the build/submit and blocks a known-duplicate, printing the
# correct next (version, buildNumber).
#
# Fires on:  real `eas build ... --profile production|testflight*`  OR  `eas submit`.
# Allows everything else. Delegates to `asc-next-build --check` (in ~/.local/bin).
# FAIL-OPEN: if ASC creds/network/app.json can't be resolved (asc-next-build
# exit 3), the hook allows the command — it never blocks legitimate work just
# because it couldn't check. Only a CONFIRMED collision (exit 2) blocks.
#
# Exit 0 = allow, Exit 2 = block (stderr surfaced to the assistant).
set -uo pipefail

input=$(cat)
command=$(printf '%s' "$input" | jq -r '.tool_input.command // ""' 2>/dev/null)
cwd=$(printf '%s' "$input" | jq -r '.cwd // ""' 2>/dev/null)
[[ -z "$command" ]] && exit 0

# Match: `eas submit ...`  OR  real `eas build ...` (not build:list/view/etc).
is_submit=0; is_build=0
[[ "$command" =~ (^|[[:space:]])eas[[:space:]]+submit([[:space:]]|$) ]] && is_submit=1
if [[ "$command" =~ (^|[[:space:]])eas[[:space:]]+build([[:space:]]|$) ]] && \
   ! [[ "$command" =~ eas[[:space:]]+build: ]]; then is_build=1; fi
[[ $is_submit -eq 0 && $is_build -eq 0 ]] && exit 0

# For `eas build`, only ASC-bound profiles matter (production / testflight*);
# development/preview are internal distribution and never hit ASC.
if [[ $is_build -eq 1 && $is_submit -eq 0 ]]; then
  if [[ "$command" =~ --profile[[:space:]]+([A-Za-z0-9_-]+) ]]; then
    prof="${BASH_REMATCH[1]}"
    [[ "$prof" == production || "$prof" == testflight* ]] || exit 0
  else
    exit 0   # no explicit profile → don't second-guess
  fi
fi

# Resolve the project dir: a leading `cd <dir>` in the command wins, else cwd.
dir="$cwd"
# NOTE: bash `[[ =~ ]]` is POSIX ERE, which has NO backreferences — a `\1` here
# matches a LITERAL "1", so the original single-pattern form never matched any
# real command and this block silently fell through to $cwd every time. In a
# worktree session that means checking the WRONG app.json, which defeats the
# guard in both directions (blocking a valid build, and missing a real
# duplicate). Quoted and unquoted forms are therefore two explicit patterns.
if [[ "$command" =~ cd[[:space:]]+\"([^\"]+)\"[[:space:]]*\&\& ]]; then
  cand="${BASH_REMATCH[1]}"
elif [[ "$command" =~ cd[[:space:]]+\'([^\']+)\'[[:space:]]*\&\& ]]; then
  cand="${BASH_REMATCH[1]}"
elif [[ "$command" =~ cd[[:space:]]+([^\"\'\&\|\;]+)[[:space:]]*\&\& ]]; then
  cand="${BASH_REMATCH[1]}"
else
  cand=""
fi
if [[ -n "$cand" ]]; then
  cand="${cand%"${cand##*[![:space:]]}"}"
  [[ -d "$cand" ]] && dir="$cand"
fi
[[ -z "$dir" ]] && dir="$PWD"

# asc-next-build lives in ~/.local/bin; if it's not installed, fail open.
tool="$(command -v asc-next-build || echo "$HOME/.local/bin/asc-next-build")"
[[ -x "$tool" ]] || exit 0

# Run the check (3s timeout-ish via the tool's own fetch; pass BW_SESSION through
# for the bitwarden credential fallback). Capture output + exit code.
out=$("$tool" --check --project-dir "$dir" 2>&1); rc=$?

if [[ $rc -eq 2 ]]; then
  printf '%s\n' "$out" >&2
  exit 2
fi
# rc 0 (ok) or 3 (couldn't resolve creds/ASC) or anything else → allow (fail-open).
exit 0
