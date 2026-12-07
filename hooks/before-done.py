#!/usr/bin/env python3
"""
before-done — Stop hook.

When Claude tries to stop responding (declares the task done), this hook
checks the project's `.claude/test-config.json` for a `runOnStop: true`
flag. If set, it runs the configured commands and blocks the stop if any
fail.

Opt-in design: a project must explicitly set `"runOnStop": true` in its
test-config.json. Without that flag, the hook is a no-op. This avoids
accidentally running heavy test suites on every routine session end.

Workspace-enforced definition of done: ADR-aligned with Jake's framework
— the workspace (folder + file) enforces the protocol, not the human's
memory.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

# Critical-path globs: edits here without an independent reviewer trigger a
# (non-blocking) warn on stop. Per-project test-config may override via the
# "criticalPaths" key.
# Note: `**/*auth*` matches auth in a basename; `**/auth/**` covers an auth/
# directory or route group (the common Next.js/Supabase layout) — both needed.
DEFAULT_CRITICAL_GLOBS = [
    "**/migrations/**", "**/auth/**", "**/*auth*", "**/*payment*", "**/webhooks/**",
]
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

# Best-effort telemetry of review-gate blocks/overrides (sibling module).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import usage_log
except Exception:  # pragma: no cover
    usage_log = None


def read_event() -> dict:
    try:
        return json.load(sys.stdin)
    except Exception:
        return {}


def find_test_config(start: Path) -> Path | None:
    """Walk up from start looking for `.claude/test-config.json`."""
    cur = start.resolve()
    while True:
        candidate = cur / ".claude" / "test-config.json"
        if candidate.is_file():
            return candidate
        if cur.parent == cur:
            return None
        cur = cur.parent


def session_made_code_edits(session_id: str, cwd: Path) -> bool:
    """Returns True if the session's JSONL contains any Edit/Write/MultiEdit/
    NotebookEdit tool_use entries. If we can't determine, default to True
    (safer to run tests than skip them).

    This prevents the Stop hook from running heavy test suites on pure-research
    or pure-Q&A turns where no code changed.
    """
    if not session_id:
        return True
    # Slug format: leading dash + cwd with / replaced by -
    # e.g. /home/dev/products/pocketplur → -home-dev-products-pocketplur
    jsonl = _session_jsonl(session_id, cwd)
    if jsonl is None:
        return True
    # Claude Code writes compact JSON ("name":"Edit"), tests may write spaced ("name": "Edit").
    edit_markers = (
        '"name":"Edit"', '"name": "Edit"',
        '"name":"Write"', '"name": "Write"',
        '"name":"MultiEdit"', '"name": "MultiEdit"',
        '"name":"NotebookEdit"', '"name": "NotebookEdit"',
    )
    try:
        with jsonl.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                for marker in edit_markers:
                    if marker in line:
                        return True
        return False
    except Exception:
        return True


def _session_jsonl(session_id: str, cwd) -> Path | None:
    """Resolve the current session's transcript JSONL, honoring
    CLAUDE_PROJECTS_DIR (tests). Returns None if it can't be located."""
    if not session_id:
        return None
    cwd_str = str(cwd).rstrip("/")
    if not cwd_str.startswith("/"):
        return None
    slug = "-" + cwd_str.lstrip("/").replace("/", "-")
    root = os.environ.get("CLAUDE_PROJECTS_DIR") or str(Path.home() / ".claude" / "projects")
    p = Path(root) / slug / f"{session_id}.jsonl"
    return p if p.is_file() else None


def _glob_to_re(glob: str) -> "re.Pattern":
    esc = re.escape(glob)
    esc = (esc.replace(r"\*\*/", "(?:.*/)?")
              .replace(r"\*\*", ".*")
              .replace(r"\*", "[^/]*")
              .replace(r"\?", "."))
    return re.compile("^" + esc + "$")


# Pure test/spec files don't, by themselves, trigger the review gate — editing
# a test for critical code isn't the same as editing the critical code.
_TEST_FILE_RE = re.compile(r"(\.(test|spec)\.[^/]+$)|(/(tests?|__tests__)/)")


def _is_test_path(p: str) -> bool:
    return bool(_TEST_FILE_RE.search(p))


def critical_review_status(session_id: str, cwd, globs) -> tuple[list[str], bool]:
    """Scan the session transcript: which critical-path *production* files were
    edited, and did a REAL independent review happen this session?

    A real review = a reviewer-agent dispatch (subagent_type containing
    'review') OR the /code-review or /security-review skill. A local CLI screen
    (panel-review / freereview) does NOT count — a screen, not a gate. Returns ([], True)
    when undeterminable so we never nag/block falsely."""
    jsonl = _session_jsonl(session_id, cwd)
    if jsonl is None:
        return ([], True)
    regexes = [_glob_to_re(g) for g in globs]
    crit: set[str] = set()
    reviewer = False
    try:
        with jsonl.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                content = (obj.get("message") or {}).get("content")
                if not isinstance(content, list):
                    continue
                for b in content:
                    if not isinstance(b, dict) or b.get("type") != "tool_use":
                        continue
                    name = b.get("name")
                    inp = b.get("input") or {}
                    if name in EDIT_TOOLS:
                        fp = inp.get("file_path") or inp.get("path") or inp.get("notebook_path")
                        if fp and not _is_test_path(str(fp)) and any(r.match(str(fp)) for r in regexes):
                            crit.add(str(fp))
                    elif name in ("Agent", "Task"):
                        st = str(inp.get("subagent_type") or inp.get("subagentType") or "")
                        if "review" in st.lower():
                            reviewer = True
                    elif name == "Skill":
                        if str(inp.get("skill") or "") in ("code-review", "security-review"):
                            reviewer = True
                    # NB: panel-review/freereview (Bash CLI screens) deliberately do NOT satisfy review.
    except Exception:
        return ([], True)
    return (sorted(crit), reviewer)


def _log_review(tag: str, crit: list[str], session_id: str, cwd) -> None:
    if usage_log is None:
        return
    try:
        files = ",".join(os.path.basename(f) for f in crit[:4])
        usage_log.log_event("Stop", event="Stop", outcome="deny",
                            detail=f"{tag}:{files}"[:200],
                            session_id=session_id, cwd=str(cwd))
    except Exception:
        pass


def _edited_code_paths(session_id: str, cwd) -> list[str]:
    """All non-test code files edited this session (for the review-coverage nudge)."""
    jsonl = _session_jsonl(session_id, cwd)
    if jsonl is None:
        return []
    paths: set[str] = set()
    try:
        with jsonl.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                content = (obj.get("message") or {}).get("content")
                if not isinstance(content, list):
                    continue
                for b in content:
                    if (isinstance(b, dict) and b.get("type") == "tool_use"
                            and b.get("name") in EDIT_TOOLS):
                        inp = b.get("input") or {}
                        fp = (inp.get("file_path") or inp.get("path")
                              or inp.get("notebook_path"))
                        if fp and not _is_test_path(str(fp)):
                            paths.add(str(fp))
    except Exception:
        return []
    return sorted(paths)


def review_coverage_nudge(event: dict) -> None:
    """Non-blocking nudge: if code changed this session but the appropriate lane
    reviewer left no artifact, suggest it. Keys off telemetry markers (panel-review
    → reviewer:<type>, freereview → reviewer:freereview), never off 'should have' —
    the lq lesson. Complements, never replaces, the critical-path review_gate.
    Never raises, never blocks."""
    try:
        import time as _t
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import review_routing as rr
        session_id = event.get("session_id") or os.environ.get("CLAUDE_SESSION_ID") or ""
        cwd = Path(event.get("cwd") or os.environ.get("PWD") or Path.cwd())
        required = rr.review_types_for_paths(_edited_code_paths(session_id, cwd))
        if not required:
            return
        db = Path.home() / ".claude" / "usage.db"
        reviewed = rr.reviewed_types(db, str(cwd), int(_t.time()) - 21600)
        missing = rr.missing_reviews(required, reviewed)
        if not missing:
            return
        recs = []
        if {"security", "architecture"} & missing:
            recs.append("`git diff | panel-review` (local, sensitive lanes)")
        if "correctness" in missing:
            recs.append("`git diff | freereview` (free cross-family, non-sensitive)")
        print(f"ℹ before-done: code changed but no {'/'.join(sorted(missing))} "
              f"review artifact this session. Consider: {' ; '.join(recs)}. "
              "(Nudge only — not a block.)", file=sys.stderr, flush=True)
    except Exception:
        pass


def review_gate(event: dict) -> int | None:
    """Critical-path REVIEW gate.

    If the session edited critical-path PRODUCTION files with no real reviewer:
      - project gated (`runOnStop` true, `reviewGate` not false) → BLOCK the stop
        (return 2), unless CLAUDE_REVIEW_SKIP=1 (then allow + log the override).
      - not gated → print a non-blocking warn and allow.
    Returns 2 to block, else None (allow). Never raises — a bug here must not
    wedge every stop."""
    review_coverage_nudge(event)  # non-blocking; never affects the return below
    try:
        session_id = event.get("session_id") or os.environ.get("CLAUDE_SESSION_ID") or ""
        cwd = Path(event.get("cwd") or os.environ.get("PWD") or Path.cwd())
        config: dict = {}
        cfg = find_test_config(cwd)
        if cfg is not None:
            try:
                config = json.loads(cfg.read_text(encoding="utf-8"))
            except Exception:
                config = {}
        globs = list(DEFAULT_CRITICAL_GLOBS)
        extra = config.get("criticalPaths")
        if isinstance(extra, list) and extra:
            globs = [str(g) for g in extra]

        crit, reviewer = critical_review_status(session_id, cwd, globs)
        if not crit or reviewer:
            return None  # nothing edited on a critical path, or review happened

        files = ", ".join(os.path.basename(f) for f in crit[:6])
        gated = bool(config.get("runOnStop")) and config.get("reviewGate", True) is not False

        if not gated:
            print(
                f"⚠ before-done REVIEW nudge: edited critical-path files ({files}) "
                "with no independent reviewer (warn only — project not gated). "
                "Run /code-review or dispatch the reviewer agent.",
                file=sys.stderr,
            )
            return None

        if os.environ.get("CLAUDE_REVIEW_SKIP"):
            _log_review("review-override", crit, session_id, cwd)
            print(
                f"⚠ before-done: critical-path REVIEW skipped via CLAUDE_REVIEW_SKIP "
                f"({files}) — recorded to telemetry. Shipping unreviewed knowingly.",
                file=sys.stderr,
            )
            return None

        _log_review("review-block", crit, session_id, cwd)
        return block(
            "before-done REVIEW gate: this session edited critical-path files "
            f"({files}) with no independent review — these touch payments / auth / "
            "migrations / webhooks.\n"
            "Satisfy it: dispatch the reviewer agent (reviewer / "
            "nextjs-supabase-reviewer) or run /code-review, then stop again. "
            "(panel-review/freereview are screens, not sufficient.)\n"
            "To ship without review, set CLAUDE_REVIEW_SKIP=1 (logged)."
        )
    except Exception:
        return None  # never wedge the stop on our account



# ---------------------------------------------------------------------------
# Background mode (2026-08-30, owner request).
#
# THE TRADEOFF, STATED: a Stop hook enforces by BLOCKING. Run the gate detached
# and it cannot block, so a naive backgrounding is indistinguishable from
# deleting the gate — you would find out a gate was red only by noticing.
#
# So background mode is a TRAILING gate rather than no gate: the run is
# detached and the stop returns immediately, the result is written to a durable
# marker, a failure fires a desktop notification, and the NEXT stop blocks on
# that failure until it is fixed or explicitly overridden. You never wait; red
# still cannot accumulate silently.
#
# Enabled per project with `"backgroundOnStop": true` alongside `"runOnStop"`.
GATE_RESULT_DIR = Path(
    os.environ.get("CLAUDE_GATE_RESULT_DIR")
    or Path.home() / ".claude" / ".gate-result"
)


def _slug(project_root: Path) -> str:
    # RESOLVED: on macOS /var is a symlink to /private/var, so the same project
    # reached by two paths would write two different markers and a failure could
    # be recorded under one and looked for under the other.
    try:
        root = project_root.resolve()
    except Exception:
        root = project_root
    return str(root).replace("/", "-").strip("-") or "root"


def _marker_path(project_root: Path) -> Path:
    return GATE_RESULT_DIR / f"{_slug(project_root)}.json"


def _tree_fingerprint(project_root: Path) -> str:
    """What the tree looked like: committed HEAD + the shape of the dirty set.

    THE MARKER RECORDED *WHAT* FAILED BUT NOT *WHAT IT RAN AGAINST*, so a
    failure stayed authoritative after the fix landed. Measured 2026-09-07: five
    consecutive stops on pocketplur blocked on cached verdicts that were already
    green — a stale `.next/types` from a branch switch, a build ledger from a
    branch 352 commits behind, ICM stamps bumped and merged hours earlier. Each
    block cost a diagnosis to conclude "this was already fixed", which is the
    exact cry-wolf that teaches people to reach for the override.

    Cheap by construction: two git reads, no hashing of file contents. A dirty
    tree folds in `git status --porcelain`, so staging or editing anything
    counts as a change even with HEAD unmoved.
    """
    def git(*args: str) -> str:
        try:
            return subprocess.run(
                ["git", *args], cwd=str(project_root), capture_output=True,
                text=True, timeout=10, check=False,
            ).stdout.strip()
        except Exception:
            return ""
    head = git("rev-parse", "HEAD")
    dirty = git("status", "--porcelain")
    if not head and not dirty:
        # Not a git repo, or git is unavailable. Return "" — an empty
        # fingerprint compares equal to itself, so the gate keeps its old
        # block-on-prior-failure behaviour rather than silently going quiet.
        return ""
    return hashlib.sha256(f"{head}\n{dirty}".encode("utf-8")).hexdigest()[:16]


def _content_fingerprint(project_root: Path) -> str:
    """HEAD + the CONTENT of every change on top of it. Stricter than `_tree_fingerprint`.

    The pass cache needs this, not the shape: `git status --porcelain` reads ` M a.txt`
    after the first edit and after the tenth, so a shape fingerprint would let a passing
    verdict stand over edits it never saw. Tracked changes are hashed through
    `git diff HEAD --binary`; untracked files by path + size + mtime (cheap, and any
    write moves the mtime). "" when undeterminable, which never matches a cached pass.
    """
    def git(*args: str) -> str | None:
        try:
            r = subprocess.run(["git", *args], cwd=str(project_root), capture_output=True,
                               text=True, timeout=20, check=False)
            return r.stdout if r.returncode == 0 else None
        except Exception:
            return None
    head = git("rev-parse", "HEAD")
    diff = git("diff", "HEAD", "--binary")
    untracked = git("ls-files", "--others", "--exclude-standard", "-z")
    if head is None or diff is None or untracked is None:
        return ""
    h = hashlib.sha256()
    h.update(head.strip().encode()); h.update(b"\0"); h.update(diff.encode("utf-8", "replace"))
    for rel in sorted(p for p in untracked.split("\0") if p):
        try:
            st = (project_root / rel).stat()
            h.update(f"\0{rel}\0{st.st_size}\0{st.st_mtime_ns}".encode("utf-8", "replace"))
        except OSError:
            h.update(f"\0{rel}\0?".encode("utf-8", "replace"))
    return h.hexdigest()[:24]


def _pass_path(project_root: Path) -> Path:
    return GATE_RESULT_DIR / f"{_slug(project_root)}.pass.json"


def _passed_already(project_root: Path) -> bool:
    """True only when the gate passed against EXACTLY this content. Never raises."""
    try:
        m = json.loads(_pass_path(project_root).read_text(encoding="utf-8"))
    except Exception:
        return False
    fp = m.get("fingerprint") or ""
    return bool(fp) and fp == _content_fingerprint(project_root)


def _record_pass(project_root: Path, fingerprint: str) -> None:
    """Record a green run against the content it STARTED on (an edit made while the gate
    ran produces a different fingerprint, so it is gated next time). Never raises."""
    if not fingerprint:
        return
    try:
        GATE_RESULT_DIR.mkdir(parents=True, exist_ok=True)
        _pass_path(project_root).write_text(json.dumps({
            "fingerprint": fingerprint,
            "passed_at": datetime.now().isoformat(timespec="seconds"),
        }), encoding="utf-8")
    except Exception:
        pass


def _runner_already_running(project_root: Path, runner: str) -> int | None:
    """The pid of a process already running this project's gate `runner`, or None.

    Two gates at once share whatever the runner shares (client-app: a scratch worktree's
    index.lock, a /tmp bundle, one test database), so the second one fails for reasons
    that have nothing to do with the code, and that failure blocks the stop. A runner
    started by hand, or by an earlier stop's background run, has its cwd at the project
    root. Linux /proc only; elsewhere this answers None and the gate runs as before.
    """
    try:
        want = " ".join(shlex.split(runner))
        root = project_root.resolve()
    except Exception:
        return None
    proc = Path("/proc")
    if not proc.is_dir() or not want:
        return None
    me = os.getpid()
    for d in proc.iterdir():
        if not d.name.isdigit() or int(d.name) == me:
            continue
        try:
            raw = (d / "cmdline").read_bytes()
            if not raw:
                continue
            cmd = " ".join(a for a in raw.decode("utf-8", "replace").split("\0") if a)
            if want not in cmd:
                continue
            if Path(os.readlink(d / "cwd")).resolve() == root:
                return int(d.name)
        except Exception:
            continue
    return None


def _read_prior_failure(project_root: Path):
    """The last background run's failure, or None. Never raises."""
    try:
        m = json.loads(_marker_path(project_root).read_text(encoding="utf-8"))
    except Exception:
        return None
    return m if m.get("status") == "fail" else None


def _write_marker(project_root: Path, payload: dict) -> None:
    try:
        GATE_RESULT_DIR.mkdir(parents=True, exist_ok=True)
        _marker_path(project_root).write_text(json.dumps(payload), encoding="utf-8")
    except Exception:
        pass


def _clear_marker(project_root: Path) -> None:
    try:
        _marker_path(project_root).unlink()
    except Exception:
        pass


def _notify(title: str, message: str) -> None:
    """Unmissable on failure — a background gate whose result nobody sees is
    the same as no gate. Best-effort on both platforms; never raises."""
    try:
        if sys.platform == "darwin":
            # Arguments, NOT interpolation. A gate failure's first line is
            # arbitrary compiler output — quotes, parens, unicode — and
            # splicing it into AppleScript source made osascript fail to
            # compile, so the one channel that reaches a human when the run is
            # detached was itself silently broken.
            subprocess.run(
                ["osascript",
                 "-e", "on run {msg, ttl}",
                 "-e", "display notification msg with title ttl",
                 "-e", "end run",
                 message.replace("\n", " ")[:200], title[:80]],
                check=False, timeout=5,
            )
        else:
            subprocess.run(["notify-send", title, message], check=False, timeout=5)
    except Exception:
        pass


def _spawn_background_gate(event: dict) -> None:
    """Re-exec this script detached, with the same event, to run the gate."""
    try:
        env = dict(os.environ)
        env["CLAUDE_GATE_BACKGROUND_RUN"] = "1"
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve())],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=env, start_new_session=True,
        )
        proc.stdin.write(json.dumps(event).encode())
        proc.stdin.close()
    except Exception as e:
        print(f"before-done: could not background the gate ({e}) — running inline",
              file=sys.stderr)
        raise


def block(reason: str) -> int:
    """Block the stop. Print JSON on stdout (Claude Code Stop-hook format)
    plus stderr human-readable message, and exit non-zero."""
    payload = {
        "decision": "block",
        "reason": reason,
    }
    try:
        print(json.dumps(payload), flush=True)
    except Exception:
        pass
    print(reason, file=sys.stderr, flush=True)
    return 2  # non-zero exit signals block to Claude Code


def _norm_cmd(item, *, tier, default_trigger):
    """Normalize a gate command (string or object) into a spec dict."""
    if isinstance(item, str):
        return {"name": item, "command": item, "enforcement": "block",
                "needsEnv": False, "trigger": default_trigger, "tier": tier}
    if not isinstance(item, dict):
        return {"name": "?", "command": "", "enforcement": "block",
                "needsEnv": False, "trigger": default_trigger, "tier": tier}
    return {
        "name": str(item.get("name") or item.get("command") or "?"),
        "command": str(item.get("command") or ""),
        "enforcement": "warn" if str(item.get("enforcement")) == "warn" else "block",
        "needsEnv": bool(item.get("needsEnv", False)),
        "trigger": str(item.get("trigger") or default_trigger),
        "tier": tier,
    }


def build_gate_commands(config, *, critical_touched, skip_production):
    """Ordered, normalized gate commands honoring tiers + triggers.

    New schema: config['gates'] = {'fast': [...], 'production': [...]}.
    Legacy schema: config['commands'] = ['pnpm test', ...] -> fast tier.
    Production-tier commands default trigger to 'criticalPathsTouched'."""
    gates = config.get("gates")
    if isinstance(gates, dict):
        fast = [_norm_cmd(c, tier="fast", default_trigger="always")
                for c in (gates.get("fast") or [])]
        prod = [_norm_cmd(c, tier="production", default_trigger="criticalPathsTouched")
                for c in (gates.get("production") or [])]
    else:
        fast = [_norm_cmd(c, tier="fast", default_trigger="always")
                for c in (config.get("commands") or [])]
        prod = []
    out = []
    for spec in fast + prod:
        if not spec["command"]:
            continue
        if spec["tier"] == "production" and skip_production:
            continue
        if spec["trigger"] == "criticalPathsTouched" and not critical_touched:
            continue
        out.append(spec)
    return out


def _primary_checkout_env(project_root, env_file):
    """The env file of the PRIMARY checkout, when `project_root` is a linked git worktree.

    A worktree never has its own `.env.local`: the file is gitignored, so it exists only in
    the checkout somebody actually pulled it into. The credential is a property of the
    MACHINE, not of the checkout — but `needsEnv` resolved it per-checkout, so every worktree
    inherited a permanent `unrunnable` WARN and the gate simply never ran there.

    Measured on pocketplur 2026-08-20: 658 `production-warn` rows since the tier was added,
    410 of them from worktrees, and ZERO runs. The standing advice was "copy the file into
    each worktree", which is a rule a human has to remember and therefore trends to zero.

    Deliberately narrow — it resolves ONE place, the primary checkout of THIS repo, and
    returns None for anything else. It never searches. Returns None when `project_root` is
    not a linked worktree (a normal clone IS its own primary, so there is nothing to borrow),
    or when the primary lacks the file too, which stays honestly unrunnable.
    """
    if not env_file:
        return None
    try:
        r = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=str(project_root),
                           capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            return None
        # `--git-common-dir` may come back relative to cwd; resolve against the project.
        common = Path(os.path.join(str(project_root), r.stdout.strip())).resolve()
        if common.name != ".git":
            return None                      # bare repo / unusual layout — do not guess
        # A normal clone is its own primary, so `cand` is the same file we already found
        # missing and this returns None without needing a special case for it. (An explicit
        # `primary == project_root` guard was written here first and removed: no mutation
        # could make it red, which means it was not doing anything.)
        cand = common.parent / env_file
        return cand if cand.is_file() else None
    except Exception:
        return None                          # fail closed: no fallback, the WARN stands


def _run_gate_command(spec, project_root, env_file):
    """Run one gate command. Returns (status, detail), status in
    'pass'|'fail'|'unrunnable'. 'unrunnable' (missing env / exit 127) is always
    a WARN, never a silent block-pass."""
    cmd = spec["command"]
    run_env = None
    if spec.get("env"):
        run_env = dict(os.environ); run_env.update(spec["env"])
    if spec["needsEnv"]:
        envf = (project_root / env_file) if env_file else None
        if envf is not None and not envf.is_file():
            borrowed = _primary_checkout_env(project_root, env_file)
            if borrowed is not None:
                # NEVER silently — borrowing another checkout's credentials is a fact the
                # reader has to be able to see in the transcript.
                print(f"\u2139 before-done: {env_file} absent here; using the PRIMARY CHECKOUT's "
                      f"copy at {borrowed} (this is a linked git worktree).", file=sys.stderr)
                envf = borrowed
        if not envf or not envf.is_file():
            return ("unrunnable", f"needsEnv set but envFile missing ({env_file!r})")
        cmd = f"set -a; . {shlex.quote(str(envf))}; set +a; {cmd}"
    try:
        timeout = int(spec.get("timeout") or 600)
        result = subprocess.run(cmd, shell=True, cwd=str(project_root),
                                capture_output=True, text=True, timeout=timeout,
                                env=run_env)
    except subprocess.TimeoutExpired:
        return ("fail", f"timed out after {timeout}s")
    except Exception as e:
        return ("fail", f"exec error: {e}")
    if result.returncode == 0:
        return ("pass", "")
    if result.returncode == 127:
        return ("unrunnable", "command not found (exit 127)")
    tail = (result.stdout or "")[-1500:] + "\n" + (result.stderr or "")[-1500:]
    return ("fail", f"exit {result.returncode}\n{tail}")


def _log_gate(tag, names, session_id, cwd):
    if usage_log is None:
        return
    try:
        usage_log.log_event("Stop", event="Stop", outcome="deny",
                            detail=f"{tag}:{','.join(names[:4])}"[:200],
                            session_id=session_id, cwd=str(cwd))
    except Exception:
        pass


def main() -> int:
    event = read_event()
    try:
        return _gate(event)
    except Exception as e:  # a bug here must never wedge the stop (fail open)
        print(f"before-done: internal error — failing open ({e})", file=sys.stderr)
        try:
            return review_gate(event) or 0
        except Exception:
            return 0


def _gate(event: dict) -> int:
    cwd = Path(event.get("cwd") or os.environ.get("PWD") or Path.cwd())
    config_path = find_test_config(cwd)
    # On every early exit we still run the REVIEW gate (it blocks only where the
    # project is gated, else warns). `review_gate(...) or 0` → 2 to block else 0.
    if config_path is None:
        return review_gate(event) or 0

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception as e:
        # malformed config — don't block on it; surface a warning to stderr
        print(f"before-done: failed to parse {config_path}: {e}", file=sys.stderr)
        return review_gate(event) or 0

    if not config.get("runOnStop"):
        return review_gate(event) or 0  # not gated → review gate warns at most

    has_gates = isinstance(config.get("gates"), dict)
    legacy_commands = config.get("commands") or []
    if not has_gates and not legacy_commands:
        return review_gate(event) or 0  # nothing to run, review gate still applies

    session_id = event.get("session_id") or os.environ.get("CLAUDE_SESSION_ID") or ""

    project_root = config_path.parent.parent  # .claude/ -> project root
    is_bg_child = bool(os.environ.get("CLAUDE_GATE_BACKGROUND_RUN"))

    # Skip if no code-editing tool calls happened this session.
    if not os.environ.get("CLAUDE_DONE_CHECK_FORCE"):
        if not session_made_code_edits(session_id, cwd):
            return review_gate(event) or 0
        # ...or if the gate already passed against exactly this content. "Edited code
        # this session" stays true for the rest of a long session, so without this every
        # reply, a plain answer included, re-ran the whole gate (owner, 2026-12-04).
        if not is_bg_child and _passed_already(project_root):
            print("before-done: the gate already passed on this exact tree — not re-running.",
                  file=sys.stderr)
            return review_gate(event) or 0

    # Which critical-path production files were edited (drives the production tier)?
    globs = list(DEFAULT_CRITICAL_GLOBS)
    extra = config.get("criticalPaths")
    if isinstance(extra, list) and extra:
        globs = [str(g) for g in extra]
    crit, _ = critical_review_status(session_id, cwd, globs)
    critical_touched = bool(crit)
    transcript_found = _session_jsonl(session_id, cwd) is not None

    skip_production = bool(os.environ.get("CLAUDE_PRODUCTION_GATE_SKIP"))
    had_production = has_gates and bool((config.get("gates") or {}).get("production"))
    if skip_production and had_production:
        _log_gate("production-gate-override", ["production"], session_id, cwd)
        print("⚠ before-done: production gate skipped via CLAUDE_PRODUCTION_GATE_SKIP "
              "— recorded to telemetry.", file=sys.stderr)

    specs = build_gate_commands(config, critical_touched=critical_touched,
                                skip_production=skip_production)
    env_file = config.get("envFile")

    # ---- `runner`: execute the RESOLVED list somewhere else (2026-09-12) ----
    #
    # client-app's gate (type-check + lint + tests + a production build) is too
    # heavy for the Mac the session runs on, and the same work is identical on
    # evo. The list itself STAYS in `commands` / `gates`: production-grade-report,
    # pg-static-check and /done-check read it, and pocketplur found out what
    # happens when the list is replaced by a wrapper — a release script read the
    # key and the release moved to the remote machine as a side effect (their
    # commit e34cf8cc). So the hook still resolves tiers, triggers and
    # enforcement here, then runs ONE command and hands it the resolved set in
    # CLAUDE_GATE_COMMANDS, one per line. The runner's exit code is the verdict.
    # `CLAUDE_GATE_LOCAL=1` runs the list on this machine as before.
    runner = config.get("runner")
    if runner and specs and not os.environ.get("CLAUDE_GATE_LOCAL"):
        specs = [{
            "name": f"runner: {runner}", "command": str(runner),
            "enforcement": "block", "needsEnv": False, "trigger": "always",
            "tier": "fast",
            # A whole gate in one command: the per-command default of 600s is
            # sized for one `pnpm test`, not for all of them plus a build.
            "timeout": int(config.get("runnerTimeout") or 1800),
            "env": {"CLAUDE_GATE_COMMANDS": "\n".join(sp["command"] for sp in specs)},
        }]
        # A gate already running here is not a pass, but racing it produces a failure
        # that is about the race, not the code. Let the stop through; that run's own
        # verdict (the session's command, or a background run's marker) is the one
        # that counts.
        running = _runner_already_running(project_root, str(runner))
        if running:
            print(f"before-done: a gate is already running for this project (pid {running}) "
                  "— not starting a second one beside it.", file=sys.stderr)
            return 0 if is_bg_child else (review_gate(event) or 0)

    # The content this run gates; recorded as passed only if it goes green.
    gated_fingerprint = _content_fingerprint(project_root)

    # ---- Background mode: the TRAILING gate (see the helpers' note) ----
    background = bool(config.get("backgroundOnStop")) and not os.environ.get(
        "CLAUDE_GATE_BACKGROUND_RUN"
    )
    if background:
        # 1. A previous background run that went RED blocks NOW. This is what
        #    keeps the gate a gate: you never wait for it, but you also cannot
        #    keep stopping on red without seeing it.
        prior = _read_prior_failure(project_root)
        if prior:
            # A recorded failure is a verdict about the tree it RAN AGAINST, not
            # about the tree in front of us. If the tree moved since, the verdict
            # says nothing about now — blocking on it reports a failure that may
            # already be fixed, and the fix is the single most likely thing to
            # have happened between that run and this stop.
            recorded = prior.get("fingerprint")
            current = _tree_fingerprint(project_root)
            if recorded and current and recorded != current:
                _clear_marker(project_root)
                print(
                    "before-done: a previous background gate failed "
                    f"({prior.get('command')}, {prior.get('finished_at')}), but the "
                    "tree has changed since — re-running rather than blocking on a "
                    "stale verdict.",
                    file=sys.stderr,
                )
                prior = None
        if prior:
            _clear_marker(project_root)  # one block per failure, not a loop
            return block(
                "before-done: the previous BACKGROUND gate run FAILED and that "
                "was never resolved.\n\n"
                f"  failing command: {prior.get('command')}\n"
                f"  finished: {prior.get('finished_at')}\n\n"
                f"{(prior.get('detail') or '').strip()[-1500:]}\n\n"
                "The tree is UNCHANGED since that run, so this failure still "
                "stands. Fix it and stop again (this block clears itself), or set "
                "backgroundOnStop:false to gate inline."
            )
        # 2. Otherwise fire and forget. The review gate still runs INLINE —
        #    it is a judgement about this session, costs nothing, and would be
        #    meaningless deferred to a detached process.
        try:
            _spawn_background_gate(event)
            print("before-done: gate running in the BACKGROUND — a failure will "
                  "notify and will block the next stop.", file=sys.stderr)
            return review_gate(event) or 0
        except Exception:
            pass  # spawning failed → fall through and gate inline
    # A production block-command gated on criticalPathsTouched cannot be
    # evaluated if the session transcript is unlocatable. Never silently skip a
    # block guarantee — surface it as a loud WARN + telemetry instead.
    undeterminable: list[tuple[dict, str]] = []
    if not transcript_found:
        g = config.get("gates")
        if isinstance(g, dict):
            for c in (g.get("production") or []):
                s = _norm_cmd(c, tier="production", default_trigger="criticalPathsTouched")
                if (s["command"] and s["trigger"] == "criticalPathsTouched"
                        and s["enforcement"] == "block"):
                    undeterminable.append(
                        (s, "criticalPathsTouched not evaluable — session transcript not found"))
        if undeterminable:
            _log_gate("production-skip-undeterminable",
                      [s["name"] for s, _ in undeterminable], session_id, cwd)
    block_fail: list[tuple[dict, str]] = []
    warn_items: list[tuple[dict, str]] = list(undeterminable)
    for spec in specs:
        status, detail = _run_gate_command(spec, project_root, env_file)
        if status == "pass":
            continue
        if status == "unrunnable" or spec["enforcement"] == "warn":
            warn_items.append((spec, detail))
        else:
            block_fail.append((spec, detail))

    if warn_items:
        lines = ["⚠ before-done: non-blocking gate warnings:"]
        for spec, detail in warn_items:
            first = (detail.splitlines() or [""])[0]
            lines.append(f"  ~ {spec['name']} [{spec['tier']}/{spec['enforcement']}]: {first}")
        print("\n".join(lines), file=sys.stderr)
        _log_gate("production-warn", [s["name"] for s, _ in warn_items], session_id, cwd)

    bg_run = bool(os.environ.get("CLAUDE_GATE_BACKGROUND_RUN"))

    if block_fail:
        if bg_run:
            # Detached: nothing is listening to stderr and there is no stop to
            # block, so the ONLY way this reaches a human is the marker + the
            # notification. Write both before anything can go wrong.
            spec, detail = block_fail[0]
            _write_marker(project_root, {
                "status": "fail",
                "command": spec["command"],
                "tier": spec["tier"],
                "detail": detail,
                "finished_at": datetime.now().isoformat(timespec="seconds"),
                "project": str(project_root),
                "fingerprint": _tree_fingerprint(project_root),
            })
            _notify(
                "Gate FAILED — pocketplur" if "pocketplur" in str(project_root)
                else f"Gate FAILED — {project_root.name}",
                f"{spec['name']}: {(detail.splitlines() or [''])[0][:120]}",
            )
            return 1
        lines = ["before-done: production gate FAILED (blocking commands); not stopping. "
                 "Fix and try again."]
        lines.append(f"Project: {project_root}")
        lines.append(f"Config:  {config_path}")
        if critical_touched and crit:
            lines.append(f"Critical-path files edited: {', '.join(os.path.basename(f) for f in crit[:6])}")
        lines.append("")
        for spec, detail in block_fail:
            lines.append(f"--- FAILED [{spec['tier']}/{spec['enforcement']}]: {spec['command']}")
            lines.append(detail)
            lines.append("")
        return block("\n".join(lines))

    # Tests passed — now the REVIEW gate (blocks if critical-path + unreviewed).
    if bg_run:
        # Green: clear any stale marker so the next stop is not blocked by an
        # old failure that has since been fixed. The review gate is skipped in
        # the child deliberately — it already ran INLINE on the real stop, where
        # it can actually block, and running it twice would double-count the
        # override telemetry.
        _clear_marker(project_root)
        _record_pass(project_root, gated_fingerprint)
        return 0
    _record_pass(project_root, gated_fingerprint)
    return review_gate(event) or 0


if __name__ == "__main__":
    sys.exit(main())
