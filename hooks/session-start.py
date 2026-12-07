#!/usr/bin/env python3
"""
session-start — SessionStart hook.

Surfaces the workspace at session entry so Claude (and the user) can see at
a glance:
  - Project-level workspace artifacts (DECISIONS.md, glossary.md, SCHEMA_CONTRACT.md, style.md)
  - Path-scoped rules in .claude/rules/
  - Skills available (user-level + project-local)
  - Subagents available (user-level)
  - Active TASKS.md state (own session vs other sessions' in-progress claims)
  - Recent git state
  - Cross-machine TASKS.md sync staleness (if .last-synced is missing or old)

Folder-structure made legible. ICM in practice: the workspace teaches Claude
what's available without requiring the user to spell it out every session.

Output: prints additional context that Claude Code prepends to the session.
Format follows the SessionStart hook protocol — JSON wrapper with
hookSpecificOutput.additionalContext.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import memory_lib as ml
except Exception:  # never let a memory-lib import error break session start
    ml = None

MAX_SKILLS_SHOWN = 30
MAX_RULES_SHOWN = 30
MAX_MEMORY_SHOWN = 40
SYNC_STALE_HOURS = 24
# How old the TASKS sync marker has to be before we try an autosync. 0 disables.
AUTOSYNC_THRESHOLD_HOURS = float(os.environ.get("CLAUDE_TASKS_AUTOSYNC_HOURS", "4"))
# How long to wait for sync-tasks before backgrounding it.
AUTOSYNC_TIMEOUT_S = float(os.environ.get("CLAUDE_TASKS_AUTOSYNC_TIMEOUT", "3"))


def find_project_root(start: Path) -> Path | None:
    cur = start.resolve()
    while True:
        if (cur / ".claude").is_dir():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent


def parse_skill_frontmatter(skill_md: Path) -> dict:
    """Best-effort YAML frontmatter parser — name + description only."""
    out: dict = {"name": skill_md.parent.name, "description": ""}
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return out
    if not text.startswith("---"):
        return out
    end = text.find("---", 3)
    if end == -1:
        return out
    fm = text[3:end]
    # Multi-line value handling for description:
    desc_match = re.search(r"^description:\s*(.+?)(?=^\w+:|---|\Z)", fm, re.MULTILINE | re.DOTALL)
    if desc_match:
        out["description"] = " ".join(desc_match.group(1).strip().split())
    name_match = re.search(r"^name:\s*(.+)$", fm, re.MULTILINE)
    if name_match:
        out["name"] = name_match.group(1).strip()
    return out


def list_skills(skills_dir: Path) -> list[dict]:
    if not skills_dir.is_dir():
        return []
    items: list[dict] = []
    for entry in sorted(skills_dir.iterdir()):
        if not entry.is_dir():
            continue
        skill_md = entry / "SKILL.md"
        if not skill_md.is_file():
            continue
        items.append(parse_skill_frontmatter(skill_md))
    return items


def list_rules(rules_dir: Path) -> list[dict]:
    if not rules_dir.is_dir():
        return []
    items: list[dict] = []
    for rule in sorted(rules_dir.glob("*.md")):
        name = rule.stem
        # Extract first non-blank line of the rule body (after frontmatter) for context.
        summary = ""
        try:
            text = rule.read_text(encoding="utf-8", errors="replace")
        except Exception:
            text = ""
        if text.startswith("---"):
            end = text.find("---", 3)
            if end != -1:
                text = text[end + 3:]
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                summary = line[:80]
                break
        items.append({"name": name, "summary": summary})
    return items


def list_agents(agents_dir: Path) -> list[dict]:
    if not agents_dir.is_dir():
        return []
    items: list[dict] = []
    for agent_md in sorted(agents_dir.glob("*.md")):
        item = parse_skill_frontmatter(agent_md)
        item["name"] = agent_md.stem
        items.append(item)
    return items


def read_tasks_state(tasks_md: Path, session_id: str) -> dict:
    """Returns {in_progress_mine: int, in_progress_others: list[(id, owner_excerpt)], total: int}."""
    out = {"in_progress_mine": 0, "in_progress_others": [], "total": 0, "path": str(tasks_md)}
    if not tasks_md.is_file():
        return out
    try:
        text = tasks_md.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return out
    # Split into task blocks by `### TASK-` headers
    blocks = re.split(r"^### TASK-", text, flags=re.MULTILINE)
    for block in blocks[1:]:
        task_id_match = re.match(r"^(\d+)", block)
        if not task_id_match:
            continue
        out["total"] += 1
        status_match = re.search(r"\*\*Status:\*\*\s*([a-z-]+)", block)
        if not status_match or status_match.group(1).strip() not in {"claimed", "in-progress"}:
            continue
        owner_match = re.search(r"\*\*Owner:\*\*\s*([^\n]+)", block)
        owner = owner_match.group(1).strip() if owner_match else ""
        if session_id and owner.startswith(session_id):
            out["in_progress_mine"] += 1
        else:
            # truncate owner blurb
            owner_short = owner[:80] + ("…" if len(owner) > 80 else "")
            out["in_progress_others"].append((task_id_match.group(1), owner_short))
    return out


def slug_for_cwd(cwd: Path) -> str:
    """Mirror Claude Code's projects-slug convention: replace / with -, prefix with -."""
    return "-" + str(cwd.resolve()).strip("/").replace("/", "-")


def short_git_state(cwd: Path) -> list[str]:
    try:
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                                cwd=str(cwd), capture_output=True, text=True, timeout=2)
        if branch.returncode != 0:
            return []
        branch_name = branch.stdout.strip()
        out = [f"Branch: {branch_name}"]
        log = subprocess.run(["git", "log", "--oneline", "-3"],
                             cwd=str(cwd), capture_output=True, text=True, timeout=2)
        if log.returncode == 0 and log.stdout:
            out.append("Recent commits:")
            for ln in log.stdout.strip().splitlines():
                out.append(f"  {ln}")
        status = subprocess.run(["git", "status", "--porcelain"],
                                cwd=str(cwd), capture_output=True, text=True, timeout=2)
        dirty = 0
        if status.returncode == 0:
            dirty = len(status.stdout.strip().splitlines())
            if dirty > 0:
                out.append(f"Uncommitted: {dirty} file(s) changed")

        # Report how many commits behind the LAST-FETCHED upstream (fail silent
        # on no-upstream / no-remote). No network fetch here: it cost ~1.1 s of
        # the 5 s hook budget; the hourly origin-parity healer fetches anyway.
        # Surface only if behind by ≥1 so the user knows to `git pull`.
        try:
            behind = subprocess.run(
                ["git", "rev-list", "--count", "HEAD..@{upstream}"],
                cwd=str(cwd), capture_output=True, text=True, timeout=2,
            )
            if behind.returncode == 0:
                n = behind.stdout.strip()
                if n.isdigit() and int(n) > 0:
                    nudge = "consider `git pull --ff-only`" if dirty == 0 else (
                        "tree is dirty — commit or stash first, then `git pull --ff-only`"
                    )
                    out.append(f"⚠ Behind origin/{branch_name} by {n} commit(s) as of the last fetch — {nudge}")
        except Exception:
            pass
        return out
    except Exception:
        return []


def session_hygiene_summary() -> list[str]:
    """Run session-hygiene and return any flags as bullet lines for the surface.

    Returns empty list on clean state, parse error, or tool not on PATH.
    Never raises — session-hygiene is informational, not blocking.
    """
    try:
        result = subprocess.run(
            ["session-hygiene", "--json"],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except Exception:
        return []
    if result.returncode == 0:
        return []  # nothing flagged
    try:
        data = json.loads(result.stdout)
    except Exception:
        return []
    out: list[str] = []
    thr = data.get("thresholds", {})
    size_mb = thr.get("size_mb", 50)
    active_big = data.get("active_large_sessions", [])
    if active_big:
        out.append(
            f"- {len(active_big)} active large session(s) ≥{size_mb} MB — "
            f"consider checkpointing to a fresh session before cache misses bite"
        )
    stale_big = data.get("stale_large_sessions", [])
    if stale_big:
        out.append(
            f"- {len(stale_big)} stale large session(s) on disk — "
            f"run `session-hygiene` to list, safe to archive"
        )
    # stale_claims are intentionally suppressed here: worktree_task_gc_section()
    # auto-archives idle claims and surfaces the remainder, so reporting them
    # again here would double-report. The large-session lines above are kept.
    return out


def session_girth_section():
    """Backstop for the session-girth nudge: surface the largest recent session's
    size so context bloat is visible even if the Stop-hook nudge isn't. Never raises.

    OPT-IN (CLAUDE_SESSION_START_GIRTH=1): token_usage.scan() globs every
    transcript under ~/.claude/projects (3.5 GB / 950 files on 2026-11-02) and
    alone cost 5.9 s of a 5 s hook budget, which silently dropped the whole
    surface for ~7 weeks. The Stop hook session-girth-nudge.py owns girth."""
    if os.environ.get("CLAUDE_SESSION_START_GIRTH") != "1":
        return []
    try:
        import sys as _sys
        from pathlib import Path as _P
        _sys.path.insert(0, str(_P(__file__).resolve().parent.parent / "lib"))
        import token_usage as tu
        import os as _os
        tier = 400000
        raw = _os.environ.get("CLAUDE_SESSION_NUDGE_CTX")
        if raw:
            try:
                tier = min(int(x) for x in raw.split(",") if x.strip())
            except Exception:
                pass
        r = tu.scan(days=7)
        if not r["sessions"]:
            return []
        top = max(r["sessions"], key=lambda s: s["cache_read"])
        # cache_read is cumulative; per-turn avg ≈ working-context proxy
        avg_ctx = top["cache_read"] // max(top["turns"], 1)
        if top["turns"] < 1500 and avg_ctx < tier:
            return []
        return [f"**🧮 context hygiene:** a recent session hit {top['turns']:,} "
                f"turns (~{avg_ctx // 1000}k avg context). Long sessions rot output "
                f"quality — prefer `/new` + resume from TASKS.md when a session balloons."]
    except Exception:
        return []


def worktree_task_gc_section(top=6):
    """Safe-auto GC for the cwd project (merged+clean worktrees removed, idle
    claims archived) + surface the risky rest. Debounced >=1h. Never raises."""
    try:
        import os as _os, subprocess as _sp, time as _time
        from pathlib import Path as _P
        marker = _P.home() / ".claude" / ".worktree-gc.lastrun"
        try:
            if marker.exists() and (_time.time() - marker.stat().st_mtime) < 3600:
                return []
        except Exception:
            pass
        r = _sp.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        if r.returncode != 0:
            return []
        repo = (r.stdout or "").strip()
        dotfiles = _P(__file__).resolve().parent.parent
        _sys = __import__("sys"); _sys.path.insert(0, str(dotfiles / "lib"))
        import worktree_task_gc as gc
        slug = "-" + repo.lstrip("/").replace("/", "-")
        proot = _os.environ.get("CLAUDE_PROJECTS_DIR") or str(_P.home() / ".claude" / "projects")
        tasks = _P(proot) / slug / "TASKS.md"
        rep = gc.run_gc(repo, tasks, proot, apply=True, cwd=str(_P.cwd()))
        try:
            marker.parent.mkdir(parents=True, exist_ok=True); marker.write_text(str(int(_time.time())))
        except Exception:
            pass
        wt, cl = rep["worktrees"], rep["claims"]
        removed = [c for c in wt["removed"] if c.get("applied")]
        risky = [c for c in wt["skipped"] if c.get("reason") in ("dirty", "unmerged")]
        needs_attention = cl.get("needs_attention", [])
        if not removed and not cl["archived"] and not risky and not needs_attention:
            return []
        out = ["**🧹 worktree/task GC:**"]
        if removed:
            out.append(f"- auto-removed {len(removed)} merged+clean worktree(s)")
        if cl["archived"]:
            out.append(f"- archived {len(cl['archived'])} idle task claim(s): {', '.join(cl['archived'][:top])}")
        for c in risky[:top]:
            out.append(f"- ⚠ kept worktree `{c.get('branch','?')}` ({c.get('reason')}) — needs you")
        for task_id in needs_attention[:top]:
            out.append(f"- ⚠ claim {task_id}: owner session not on this machine (live on the other box?) — review manually")
        return out
    except Exception:
        return []


def opportunities_section(top=3):
    """Top telemetry-ranked infra-improvement candidates (read-only). Never raises."""
    try:
        import sys as _sys
        from pathlib import Path as _P
        dotfiles = _P(__file__).resolve().parent.parent
        _sys.path.insert(0, str(dotfiles / "lib"))
        import infra_opportunities as io
        home = _P.home()
        cands = io.gather(home / ".claude" / "usage.db",
                          home / ".claude" / "anomalies.log",
                          home / ".claude" / "infra-heal.log",
                          io.skill_names_from_disk(dotfiles))
        if not cands:
            return []
        out = [f"**💡 infra opportunities (top {min(top, len(cands))} — `infra-opportunities`):**"]
        for c in cands[:top]:
            out.append(f"- {c['title']} — {c['evidence']}")
        return out
    except Exception:
        return []


_SYNC_FAILCOUNT = Path.home() / ".claude" / ".tasks-sync-failcount"
_ANOMALIES_LOG = Path.home() / ".claude" / "anomalies.log"
# How many consecutive failures before we escalate from a session-start line
# to a desktop notification.
SYNC_FAIL_NOTIFY_AT = int(os.environ.get("CLAUDE_TASKS_SYNC_NOTIFY_AT", "2"))


def _classify_sync_error(log_text: str) -> str | None:
    """Map a sync-tasks log tail to a concise human reason, or None if it
    shows success / no error. Pure function — easy to test."""
    if not log_text:
        return None
    low = log_text.lower()
    # An explicit success marker with no later error means the run was fine.
    if "✓ sync complete" in log_text and "rsync error" not in low and "rsync failed" not in low:
        return None
    if "connection timed out" in low or ("connect to host" in low and "timed out" in low):
        return "Mac unreachable over Tailscale (ssh connect timed out)"
    if "could not resolve hostname" in low or "name or service not known" in low:
        return "remote host name did not resolve (Tailscale node down?)"
    if "connection refused" in low:
        return "remote ssh refused the connection"
    if "permission denied" in low:
        return "ssh permission denied (key/auth issue)"
    if "host key verification failed" in low:
        return "ssh host-key verification failed"
    if "rsync error" in low or "rsync failed" in low or "marker not updated" in low:
        # Fall back to the last non-empty line for the specific code.
        for ln in reversed(log_text.splitlines()):
            if ln.strip():
                return ln.strip()[:160]
        return "rsync failed (see log)"
    return None


def _read_failcount(failcount_path: Path = _SYNC_FAILCOUNT) -> int:
    try:
        return int(failcount_path.read_text().strip() or "0")
    except Exception:
        return 0


def _reset_sync_failcount(failcount_path: Path = _SYNC_FAILCOUNT) -> None:
    try:
        failcount_path.write_text("0")
    except Exception:
        pass


def _record_sync_failure(
    reason: str,
    *,
    failcount_path: Path = _SYNC_FAILCOUNT,
    anomalies_path: Path = _ANOMALIES_LOG,
) -> int:
    """Increment the consecutive-failure counter, append a tagged anomalies.log
    line, and fire a desktop notification once the count crosses the threshold.
    Returns the new count. Best-effort; never raises."""
    count = _read_failcount(failcount_path) + 1
    try:
        failcount_path.write_text(str(count))
    except Exception:
        pass
    try:
        anomalies_path.parent.mkdir(parents=True, exist_ok=True)
        with anomalies_path.open("a", encoding="utf-8") as f:
            # 5-col shape matching anomaly-alert.py: ts, tag, bytes, session, detail
            f.write(f"{int(time.time())}\tTASKS-SYNC-FAIL\t0\t-\t{reason} (x{count})\n")
    except Exception:
        pass
    if count >= SYNC_FAIL_NOTIFY_AT and shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", "-u", "normal", "-a", "claude-code",
                 f"TASKS cross-machine sync failing (x{count})", reason],
                timeout=2, check=False,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
    return count


def _detect_prior_sync_failure(log_path: Path, marker: Path) -> str | None:
    """If the most recent autosync attempt errored (and the marker is still
    stale), return its reason. Catches failures that happened asynchronously
    after the previous session's 3s wait timed out."""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    # Only look at the last autosync block.
    blocks = text.split("session-start autosync ---")
    tail = blocks[-1] if blocks else text
    return _classify_sync_error(tail)


def autosync_tasks_if_stale() -> str | None:
    """
    If the TASKS sync marker is older than AUTOSYNC_THRESHOLD_HOURS,
    spawn `sync-tasks both` and wait up to AUTOSYNC_TIMEOUT_S for it
    to finish. If it finishes in time, the marker auto-updates (the
    sync-tasks script does that). If not, the subprocess is left
    running in the background and the user gets a "still running"
    line; the next session benefits.

    Returns a one-line status (string) for the surface, or None when
    autosync is disabled or sync is already fresh.
    """
    if AUTOSYNC_THRESHOLD_HOURS <= 0:
        return None  # disabled via env

    marker = Path.home() / ".claude" / ".tasks-last-synced"
    age_h: float | None = None
    if marker.is_file():
        try:
            age_h = (time.time() - marker.stat().st_mtime) / 3600
        except Exception:
            age_h = None
        if age_h is not None and age_h < AUTOSYNC_THRESHOLD_HOURS:
            _reset_sync_failcount()  # marker fresh → sync is working; clear escalation
            return None  # fresh enough

    sync_tasks = shutil.which("sync-tasks") or str(Path.home() / ".local" / "bin" / "sync-tasks")
    if not Path(sync_tasks).is_file():
        return "TASKS autosync: sync-tasks not installed. Set CLAUDE_TASKS_AUTOSYNC_HOURS=0 to silence."

    log_path = Path.home() / ".claude" / ".tasks-autosync.log"
    age_blurb = f"{age_h:.0f}h ago" if age_h is not None else "never"

    # The previous attempt may have failed asynchronously (after that session's
    # short wait timed out). Detect + record it now so it can't rot unseen.
    prior_fail = _detect_prior_sync_failure(log_path, marker)
    prior_line = None
    if prior_fail:
        n = _record_sync_failure(prior_fail)
        prior_line = (
            f"⚠ TASKS cross-machine sync FAILED (x{n}): {prior_fail}. "
            f"Last good sync {age_blurb}. Treat cross-machine TASKS state as stale. "
            f"Fix: `tailscale status`, wake the Mac, re-run `sync-tasks both`. (log: {log_path})"
        )
    try:
        logf = open(log_path, "a")
        logf.write(f"\n--- {datetime.datetime.now().isoformat()} session-start autosync ---\n")
        logf.flush()
        proc = subprocess.Popen(
            [sync_tasks, "both"],
            stdout=logf, stderr=subprocess.STDOUT,
            start_new_session=True,  # detach so it survives if hook returns
        )
    except Exception as e:
        return f"TASKS autosync failed to start: {e}"

    try:
        proc.wait(timeout=AUTOSYNC_TIMEOUT_S)
        # Marker should be fresh now if sync-tasks succeeded.
        if marker.is_file():
            new_age_min = (time.time() - marker.stat().st_mtime) / 60
            if new_age_min < 1:
                _reset_sync_failcount()  # recovered
                return f"✓ TASKS auto-synced (was stale {age_blurb})"
        # Ran to completion but didn't refresh the marker → a real failure.
        reason = _detect_prior_sync_failure(log_path, marker) or "sync-tasks ran but marker not refreshed"
        n = _record_sync_failure(reason)
        return (f"⚠ TASKS sync FAILED (x{n}): {reason}. Last good sync {age_blurb}. "
                f"Fix: wake the Mac + `sync-tasks both`. (log: {log_path})")
    except subprocess.TimeoutExpired:
        # Still running past our short wait; it'll finish in the background and
        # the NEXT session's prior-failure check will catch a failure if it errors.
        bg = f"TASKS auto-syncing in background (last synced {age_blurb}) — see {log_path}"
        return f"{prior_line}\n{bg}" if prior_line else bg


def sync_staleness() -> str | None:
    """Fallback warning when autosync is disabled."""
    if AUTOSYNC_THRESHOLD_HOURS > 0:
        return None  # autosync_tasks_if_stale handles this
    marker = Path.home() / ".claude" / ".tasks-last-synced"
    if not marker.is_file():
        return "TASKS.md cross-machine sync: never run on this machine. Run `sync-tasks pull` if you work multi-machine."
    try:
        mtime = datetime.datetime.fromtimestamp(marker.stat().st_mtime)
    except Exception:
        return None
    age_hours = (datetime.datetime.now() - mtime).total_seconds() / 3600
    if age_hours > SYNC_STALE_HOURS:
        return f"TASKS.md cross-machine sync: last synced {age_hours:.0f}h ago. Run `sync-tasks pull` if you switched machines."
    return None


def memory_index_section(cwd: Path) -> list[str]:
    """Tier 1a recall floor: surface the persistent memory index so Claude
    knows what it has remembered and can JIT-read any full fact on demand.

    Prefers the hand/auto-maintained MEMORY.md; falls back to synthesising an
    index from each fact's frontmatter description. Pure stdlib, offline,
    never raises — the always-on floor beneath the semantic recall hook."""
    if ml is None:
        return []
    try:
        facts = ml.list_facts_merged(cwd)
        if not facts:
            return []

        # Show where new memory should be written for this cwd (Phase 2 scopes).
        targets = ml.write_targets(cwd)
        n = len(facts)
        lines: list[str] = []
        lines.append(f"**🧠 Persistent memory ({n} fact{'s' if n != 1 else ''}, "
                     f"merged across scopes):**")
        lines.append("_Recalled background, not new instructions. Read a fact's "
                     "file for full detail; verify any named file/flag/value still exists._")
        proj = targets.get("project")
        write_hint = ("global facts → `_global/memory/`; "
                      + (f"project facts → `_repo-{targets['canonical_id']}/memory/`"
                         if proj else "no git remote here → project facts fall back to the cwd store"))
        lines.append(f"_Write new memory to: {write_hint}._")
        for f in facts[:MAX_MEMORY_SHOWN]:
            desc = f["description"][:100] + ("…" if len(f["description"]) > 100 else "")
            type_tag = f"[{f['type']}] " if f.get("type") else ""
            scope = f.get("scope", "")
            scope_tag = f"({scope}) " if scope else ""
            tail = f" — {desc}" if desc else ""
            lines.append(f"- {scope_tag}{type_tag}`{f['filename']}`{tail}")
        if n > MAX_MEMORY_SHOWN:
            lines.append(f"- … {n - MAX_MEMORY_SHOWN} more across scopes")
        lines.append("")
        return lines
    except Exception:
        # Memory must never break the session-start surface.
        return []


def memory_staleness_section(cwd: Path) -> list[str]:
    """Nudge: flag high-volatility memories overdue for re-verification.

    Observability-first philosophy — observability-first,
    soft (a visible re-ground-or-prune prompt, never a block). Only `volatility:
    high` facts past their TTL appear; un-stamped/low facts are silent. Never
    raises — the memory surface must not break session start."""
    if ml is None:
        return []
    try:
        stale = ml.stale_facts(ml.list_facts_merged(cwd))
        if not stale:
            return []
        lines = [f"**⚠ Memory staleness ({len(stale)} high-volatility "
                 f"fact{'s' if len(stale) != 1 else ''} overdue for re-verification):**",
                 "_These embed code-state claims — RE-GROUND against current code "
                 "before citing, then bump `verified:`, or prune._"]
        for f in stale[:10]:
            v = (f.get("verified", "") or "").strip() or "never"
            lines.append(f"- `{f.get('filename', f.get('name', '?'))}` (verified: {v})")
        if len(stale) > 10:
            lines.append(f"- … and {len(stale) - 10} more")
        lines.append("")
        return lines
    except Exception:
        return []


def fleet_map_section() -> list[str]:
    """One routing line, never the map itself: the catalog is opened when a
    question needs it. Reads the generated index only (no hashing at start)."""
    try:
        m = Path(__file__).resolve().parent.parent / "map"
        idx = (m / "objects" / "_index.md").read_text(encoding="utf-8")
        n = idx.count(" — verified — ") + idx.count(" — stale — ")
        stale = idx.count(" — stale — ")
        note = f", {stale} stale" if stale else ""
        return [f"_Fleet map: `~/dotfiles/map/CLAUDE.md` ({n} machine and system cards{note}) — "
                f"open the catalog and one card for 'what is X' or 'what does this change hit'._", ""]
    except Exception:
        return []


def clobber_audit_section() -> list[str]:
    """Gap-1 watcher (2026-06-09 cross-machine gap closure): audit the
    memory-sync clobber backups — the losers of last-write-wins overwrites —
    surface a verdict line, and prune verified-clean dirs past the grace
    window. Suspects are precision-first (a flagged dir almost always means a
    really lost index line) and are never auto-pruned. Pure-local file I/O,
    fail-open — must never break the session-start surface."""
    try:
        libdir = str(Path(__file__).resolve().parent.parent / "lib")
        if libdir not in sys.path:
            sys.path.insert(0, libdir)
        import clobber_audit_lib as cal
        rep = cal.run_audit()
        if not rep["dirs"]:
            return []
        if not rep["suspect"]:
            return [f"_{cal.summary_line(rep)}_", ""]
        lines = [f"**⚠ {cal.summary_line(rep)} — possible lost memory lines:**"]
        for stamp, e in rep["dirs"].items():
            if e["verdict"] == "suspect":
                for d in e["details"][:3]:
                    lines.append(f"- `{stamp}`: {d}")
        lines.append("_Restore the lost line from the backup under "
                     "`~/.claude/.memory-sync-clobbered/` (or prune the orphan "
                     "fact); suspects re-check every session and flip clean "
                     "once resolved._")
        lines.append("")
        return lines
    except Exception:
        return []


def settings_drift_note() -> str | None:
    """Gap-3 nudge: the harness writes volatile keys (model, theme) straight
    into the symlinked, git-tracked settings.json — uncommitted drift silently
    desyncs the machines' harness config. Surface it; the human decides
    commit vs revert. Fail-open."""
    try:
        dotfiles = Path(__file__).resolve().parent.parent
        p = subprocess.run(
            ["git", "-C", str(dotfiles), "status", "--porcelain", "--",
             "settings.json"], capture_output=True, text=True, timeout=5)
        if p.returncode == 0 and (p.stdout or "").strip():
            return ("⚠ dotfiles settings.json has uncommitted drift — commit "
                    "or revert (`git -C ~/dotfiles diff settings.json`); "
                    "until then the two machines disagree on harness config.")
    except Exception:
        pass
    return None


def build_context(cwd: Path, session_id: str) -> str:
    lines: list[str] = []
    lines.append("## Session-start workspace surface")
    lines.append("")
    lines.append(f"_Auto-generated by session-start hook. Working dir: `{cwd}`._")
    lines.append("")

    # Auto-scaffold the production-grade gate into a qualifying new project.
    # Fail-open: maybe_autoscaffold never raises; a failure here must not block
    # the workspace surface. Runs before the artifacts block so a freshly
    # scaffolded test-config.json is then surfaced normally below.
    try:
        import pg_init_lib as _pg
        _res = _pg.maybe_autoscaffold(cwd)
        if _res is not None and not _res.created and _res.rules_added:
            lines.append(
                f"**🔧 pg-init:** pinned {len(_res.rules_added)} production-grade rule(s) "
                f"into `.claude/rules/` ({', '.join(_res.rules_added)}) — commit them."
            )
            lines.append("")
        elif _res is not None and _res.created:
            _extra = f" + {len(_res.rules_added)} rules" if _res.rules_added else ""
            lines.append(
                f"**🔧 pg-init:** scaffolded a {_res.stack} gate "
                f"(`.claude/test-config.json`{_extra}) — this project is now gated."
            )
            lines.append("")
    except Exception:
        pass

    # Infra self-test: surface any non-pass result from the latest run, and kick
    # a background run if the ledger is stale (keeps machines without cron fresh).
    # Fail-open: never blocks session entry.
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
        import infra_selftest as _ist
        _stl = _ist.session_surface_lines()
        if _stl:
            lines.extend(_stl)
            lines.append("")
        if _ist.ledger_is_stale() and _ist.should_run_background():
            import subprocess as _sp
            _bin = str(Path(__file__).resolve().parent.parent / "bin" / "infra-selftest")
            _sp.Popen([sys.executable, _bin], stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
                      stdin=_sp.DEVNULL, start_new_session=True)
    except Exception:
        pass

    # Project root
    project_root = find_project_root(cwd)
    if project_root and project_root != cwd:
        lines.append(f"**Project root:** `{project_root}`")
        lines.append("")
    elif project_root:
        lines.append(f"**Project root:** `{project_root}` (cwd is the root)")
        lines.append("")

    # Workspace artifacts at project level
    if project_root:
        claude_dir = project_root / ".claude"
        artifacts: list[str] = []
        for name in ("DECISIONS.md", "glossary.md", "SCHEMA_CONTRACT.md", "style.md", "test-config.json"):
            for p in (claude_dir / name, project_root / name):
                if p.is_file():
                    rel = p.relative_to(project_root)
                    artifacts.append(f"`{rel}`")
                    break
        if (project_root / "CLAUDE.md").is_file():
            artifacts.insert(0, "`CLAUDE.md`")
        if (project_root / "CLAUDE.local.md").is_file():
            artifacts.append("`CLAUDE.local.md` (machine-local, gitignored)")
        if artifacts:
            lines.append("**Workspace artifacts (read these for project context):**")
            for a in artifacts:
                lines.append(f"- {a}")
            lines.append("")

    # Persistent memory index (Tier 1a recall floor) — cwd-keyed, runs
    # regardless of project_root.
    lines.extend(memory_index_section(cwd))
    # Anti-staleness nudge: high-volatility memories overdue for re-verification.
    lines.extend(memory_staleness_section(cwd))
    # Clobber-audit: watch the cross-machine sync divergence window (gap 1).
    lines.extend(fleet_map_section())
    lines.extend(clobber_audit_section())

    # Rules
    rules: list[dict] = []
    if project_root:
        rules = list_rules(project_root / ".claude" / "rules")
    if rules:
        lines.append(f"**Path-scoped rules ({len(rules)}):**")
        for r in rules[:MAX_RULES_SHOWN]:
            sum_part = f" — {r['summary']}" if r['summary'] else ""
            lines.append(f"- `{r['name']}`{sum_part}")
        if len(rules) > MAX_RULES_SHOWN:
            lines.append(f"- … {len(rules) - MAX_RULES_SHOWN} more")
        lines.append("")

    # Skills — user + project
    user_skills = list_skills(Path.home() / ".claude" / "skills")
    proj_skills: list[dict] = []
    if project_root:
        proj_skills = list_skills(project_root / ".claude" / "skills")
    if user_skills or proj_skills:
        total = len(user_skills) + len(proj_skills)
        lines.append(f"**Skills available ({total}):**")
        for s in user_skills:
            desc = s["description"][:110] + ("…" if len(s["description"]) > 110 else "")
            lines.append(f"- `/{s['name']}` (user) — {desc}")
        for s in proj_skills:
            desc = s["description"][:110] + ("…" if len(s["description"]) > 110 else "")
            lines.append(f"- `/{s['name']}` (project) — {desc}")
        lines.append("")

    # Subagents (user-level)
    agents = list_agents(Path.home() / ".claude" / "agents")
    if agents:
        lines.append(f"**Subagents available ({len(agents)}):**")
        for a in agents:
            desc = a["description"][:120] + ("…" if len(a["description"]) > 120 else "")
            lines.append(f"- `{a['name']}` — {desc}")
        lines.append("")

    # TASKS.md state
    tasks_paths = []
    # Project's own TASKS.md (under ~/.claude/projects/<slug>)
    if project_root:
        slug = slug_for_cwd(project_root)
        tasks_paths.append(Path.home() / ".claude" / "projects" / slug / "TASKS.md")
    # Projects-root TASKS.md (always)
    tasks_paths.append(Path.home() / ".claude" / "projects" / "-home-dev-projects" / "TASKS.md")
    seen: set[Path] = set()
    for tp in tasks_paths:
        if tp.resolve() in seen:
            continue
        seen.add(tp.resolve())
        state = read_tasks_state(tp, session_id)
        if state["total"] == 0:
            continue
        rel = tp
        lines.append(f"**TASKS.md `{rel}`:**")
        lines.append(f"- Total tasks: {state['total']}")
        lines.append(f"- In-progress (yours): {state['in_progress_mine']}")
        if state["in_progress_others"]:
            lines.append(f"- In-progress (OTHER sessions — do NOT edit their claimed files):")
            for tid, owner in state["in_progress_others"]:
                lines.append(f"  - TASK-{tid} — {owner}")
        lines.append("")

    # Git state
    git = short_git_state(cwd)
    if git:
        lines.append("**Git state:**")
        for ln in git:
            lines.append(f"- {ln}" if not ln.startswith("  ") else ln)
        lines.append("")

    # Session hygiene — oversized JSONLs + stale TASKS claims
    hygiene = session_hygiene_summary()
    if hygiene:
        lines.append("**⚠ Session hygiene:**")
        lines.extend(hygiene)
        lines.append("")

    # Infra opportunities — top telemetry-ranked improvement candidates (read-only)
    opps = opportunities_section()
    if opps:
        lines.extend(opps)
        lines.append("")

    # Worktree/task GC — safe-auto removes merged+clean worktrees, archives idle
    # claims, and surfaces risky items (dirty/unmerged worktrees) for the human.
    # Debounced ≥1h. Stale-claim reporting here supersedes the session-hygiene
    # stale_claims surface (which is suppressed below to avoid double-reporting).
    gc_lines = worktree_task_gc_section()
    if gc_lines:
        lines.extend(gc_lines)
        lines.append("")

    # Context-hygiene backstop — surface large session girth from recent history
    girth = session_girth_section()
    if girth:
        lines.extend(girth)
        lines.append("")

    # TASKS cross-machine autosync (or fallback warning if autosync disabled)
    autosync_msg = autosync_tasks_if_stale()
    if autosync_msg:
        lines.append("**" + autosync_msg + "**")
        lines.append("")
    else:
        stale = sync_staleness()
        if stale:
            lines.append("**⚠ " + stale + "**")
            lines.append("")

    # settings.json drift nudge (gap 3)
    drift = settings_drift_note()
    if drift:
        lines.append("**" + drift + "**")
        lines.append("")

    # Closing rubric
    lines.append("---")
    lines.append("_If this surface is wrong (stale entries, missing artifacts), the project's `.claude/` is the source of truth — fix there. The hook regenerates this on every session._")

    return "\n".join(lines)


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except Exception:
        event = {}

    cwd = Path(event.get("cwd") or os.environ.get("PWD") or Path.cwd())
    session_id = event.get("session_id") or os.environ.get("CLAUDE_SESSION_ID") or ""

    try:
        ctx = build_context(cwd, session_id)
    except Exception as e:
        # Never block session start. Surface a brief error to stderr.
        print(f"session-start: error building context: {e}", file=sys.stderr)
        return 0

    out = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": ctx,
        }
    }
    try:
        print(json.dumps(out), flush=True)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
