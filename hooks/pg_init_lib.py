"""pg-init: auto-scaffold the production-grade runOnStop gate into new projects.

Pure stdlib. Public entry points that run under a hook (maybe_autoscaffold) are
fail-open: they never raise into the caller. See
docs/superpowers/archive/specs/2026-06-08-pg-init-autoscaffold-design.md
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

TEMPLATES_RULES = Path(__file__).resolve().parent.parent / "templates" / "production-grade-rules"

# manifest filename -> stack id (ordered: first match wins)
MANIFESTS = (
    ("package.json", "node"),
    ("pyproject.toml", "python"),
    ("go.mod", "go"),
    ("Cargo.toml", "rust"),
)


def repo_root(start) -> "Path | None":
    """Walk up from `start` to the nearest dir containing `.git`."""
    cur = Path(start).resolve()
    while True:
        if (cur / ".git").exists():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent


def detect_stack(cwd) -> "str | None":
    root = repo_root(cwd)
    if root is None:
        return None
    for manifest, stack in MANIFESTS:
        if (root / manifest).is_file():
            return stack
    return None


DEFAULT_ROOTS = ("~/Developer", "/home/dev/products", "/home/dev/clients", "/home/dev/personal",
                 "/srv/dev/products", "/srv/dev/clients", "/srv/dev/personal")  # bind-mount twins


def _roots() -> "list[Path]":
    raw = os.environ.get("PG_INIT_ROOTS")
    # Skip empty segments — a stray colon ("x:") would otherwise resolve "" to
    # cwd and silently widen the qualifying scope to everything under cwd.
    parts = [p for p in raw.split(":") if p.strip()] if raw else list(DEFAULT_ROOTS)
    out = []
    for p in parts:
        try:
            out.append(Path(p).expanduser().resolve())
        except Exception:
            continue
    return out


def _under_roots(path: Path) -> bool:
    rp = path.resolve()
    return any(rp == r or r in rp.parents for r in _roots())


def _manual_gate_reason(root: Path) -> str:
    """A test-config with runOnStop:false AND a non-empty `runOnStopReason`
    is a deliberate manual gate (/done-check + PR CI), not a conformance gap."""
    cfg = root / ".claude" / "test-config.json"
    try:
        d = json.loads(cfg.read_text(encoding="utf-8"))
        if d.get("runOnStop") is False and str(d.get("runOnStopReason") or "").strip():
            return str(d["runOnStopReason"]).strip()
    except Exception:
        pass
    return ""


def has_runonstop_gate(root: Path) -> bool:
    cfg = root / ".claude" / "test-config.json"
    if not cfg.is_file():
        return False
    try:
        return bool(json.loads(cfg.read_text(encoding="utf-8")).get("runOnStop"))
    except Exception:
        return False


def qualifies(cwd) -> "tuple[bool, str]":
    """All conditions must hold. Returns (ok, reason) — reason explains a skip."""
    root = repo_root(cwd)
    if root is None:
        return (False, "no git repo")
    if root == (Path.home() / "dotfiles").resolve() or root.name == "dotfiles":
        return (False, "dotfiles repo excluded")
    if not _under_roots(root):
        return (False, "outside project roots")
    if detect_stack(root) is None:
        return (False, "no recognized manifest")
    if (root / ".claude" / ".no-gate").is_file():
        return (False, "opted out (.no-gate)")
    if has_runonstop_gate(root):
        return (False, "already gated")
    return (True, "qualifies")


CRITICAL_PATHS = [
    "**/payment*", "**/booking*", "**/auth/**",
    "**/webhooks/**", "**/migrations/**", "**/rls*",
]


def _node_pm(root: Path) -> str:
    if (root / "pnpm-lock.yaml").is_file():
        return "pnpm"
    if (root / "yarn.lock").is_file():
        return "yarn"
    if (root / "package-lock.json").is_file():
        return "npm"
    # No lockfile: honor an explicit packageManager field, else npm (always
    # present with node) — don't assume pnpm and emit commands that 127.
    try:
        pm = (json.loads((root / "package.json").read_text(encoding="utf-8"))
              .get("packageManager") or "")
        for cand in ("pnpm", "yarn", "npm"):
            if pm.startswith(cand):
                return cand
    except Exception:
        pass
    return "npm"


def _node_scripts(root: Path) -> dict:
    try:
        return json.loads((root / "package.json").read_text(encoding="utf-8")).get("scripts") or {}
    except Exception:
        return {}


def _node_gate(root: Path):
    pm = _node_pm(root)
    scripts = _node_scripts(root)
    fast, prod = [], []
    for keys, name, enf in (
        (("type-check", "typecheck"), "typecheck", "block"),
        (("lint",), "lint", "block"),
        (("test",), "test", "block"),
        (("build",), "build", "block"),
    ):
        key = next((k for k in keys if k in scripts), None)
        if key:
            fast.append({"name": name, "command": f"{pm} {key}", "enforcement": enf})
    if shutil.which("gitleaks"):
        fast.append({"name": "secrets", "command": "gitleaks detect --no-banner --redact", "enforcement": "block"})
    if shutil.which("semgrep"):
        fast.append({"name": "sast", "command": "semgrep scan --error --quiet --exclude node_modules", "enforcement": "warn"})
    if "test:e2e" in scripts:
        prod.append({"name": "e2e", "command": f"{pm} test:e2e", "enforcement": "block",
                     "trigger": "criticalPathsTouched", "needsEnv": True})
    if (root / "supabase" / "tests" / "rls.sql").is_file():
        prod.append({"name": "rls",
                     "command": 'psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f supabase/tests/rls.sql',
                     "enforcement": "block", "trigger": "criticalPathsTouched", "needsEnv": True})
    return fast, prod


def _go_gate(root: Path):
    fast = [
        {"name": "vet", "command": "go vet ./...", "enforcement": "block"},
        {"name": "build", "command": "go build ./...", "enforcement": "block"},
        {"name": "test", "command": "go test ./...", "enforcement": "block"},
    ]
    return fast, []


def _rust_gate(root: Path):
    fast = [
        {"name": "check", "command": "cargo check", "enforcement": "block"},
        {"name": "clippy", "command": "cargo clippy -- -D warnings", "enforcement": "block"},
        {"name": "test", "command": "cargo test", "enforcement": "block"},
    ]
    return fast, []


def _python_gate(root: Path):
    fast = []
    if shutil.which("ruff"):
        fast.append({"name": "ruff", "command": "ruff check .", "enforcement": "block"})
    if shutil.which("mypy"):
        fast.append({"name": "mypy", "command": "mypy .", "enforcement": "warn"})
    if shutil.which("pytest"):
        fast.append({"name": "pytest", "command": "pytest -q", "enforcement": "block"})
    return fast, []


_STACK_GATE = {"node": _node_gate, "python": _python_gate, "go": _go_gate, "rust": _rust_gate}


def build_gate(cwd, stack) -> dict:
    root = repo_root(cwd) or Path(cwd).resolve()
    builder = _STACK_GATE.get(stack)
    fast, prod = builder(root) if builder else ([], [])
    cfg = {
        "runOnStop": True,
        "reviewGate": True,
        "gates": {"fast": fast, "production": prod},
        "criticalPaths": list(CRITICAL_PATHS),
    }
    if any(g.get("needsEnv") for g in prod):
        cfg["envFile"] = ".env.local"
    return cfg


@dataclass
class ScaffoldResult:
    root: Path
    created: bool = False          # wrote test-config.json this call
    would_create: bool = False     # dry-run: would have written
    rules_added: list = field(default_factory=list)
    reason: str = ""
    stack: "str | None" = None


def scaffold(cwd, *, dry_run: bool, force: bool) -> ScaffoldResult:
    """Add .claude/test-config.json (+ absent pg-*.md rules). Only ADDS; never
    overwrites an existing gate unless force. Idempotent."""
    root = repo_root(cwd) or Path(cwd).resolve()
    ok, reason = qualifies(root)
    if not ok and not force:
        return ScaffoldResult(root=root, reason=reason)
    stack = detect_stack(root)
    cfg = build_gate(root, stack)
    claude = root / ".claude"
    target = claude / "test-config.json"
    res = ScaffoldResult(root=root, stack=stack, reason="ok")

    if dry_run:
        res.would_create = not target.is_file() or force
        return res

    claude.mkdir(parents=True, exist_ok=True)
    if not target.is_file() or force:
        target.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        res.created = True

    res.rules_added = pin_missing_rules(root)
    return res


def _pg_skip(root: Path) -> set:
    """Rule basenames listed one-per-line in <root>/.claude/.pg-skip are never
    pinned (e.g. pg-payment-integrity on a repo with no payments surface)."""
    try:
        return {ln.strip() for ln in (root / ".claude" / ".pg-skip").read_text(
            encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")}
    except Exception:
        return set()


def pin_missing_rules(root) -> list:
    """Copy absent pg-*.md rules into <root>/.claude/rules (never overwrite,
    never touch test-config.json). Returns the basenames added. Audit A10
    (2026-11-02): rules used to be copied only on first scaffold, so an
    already-gated repo (client-app) carried a gate and 0/5 rules for months."""
    root = Path(root)
    added: list = []
    if not TEMPLATES_RULES.is_dir():
        return added
    skip = _pg_skip(root)
    rules = root / ".claude" / "rules"
    rules.mkdir(parents=True, exist_ok=True)
    for src in sorted(TEMPLATES_RULES.glob("pg-*.md")):
        if src.name in skip:
            continue
        dst = rules / src.name
        if not dst.exists():
            shutil.copyfile(src, dst)
            added.append(src.name)
    return added


@dataclass
class RepoStatus:
    name: str
    path: Path
    status: str   # GATED | MANUAL_GATE | OPTED_OUT | PENDING | CONFIG_NO_GATE


# Dirs we never descend into while discovering repos.
_PRUNE_DIRS = {
    ".git", "node_modules", ".next", ".turbo", "dist", "build", "vendor",
    "target", ".venv", "venv", "__pycache__", ".pytest_cache", ".cache",
}


def discover_repos(roots=None, max_depth: int = 3) -> "list[Path]":
    """Walk each root up to `max_depth` levels and yield every gateable repo
    (git + recognized manifest). Stops descending at a repo boundary — a
    monorepo's packages are not separate projects — and prunes noise dirs.

    This gives `audit` the same any-depth reach that `qualifies` already has,
    so the flat Mac layout and the nested evo layout (projects/<cat>/<repo>)
    are both covered with no per-machine config."""
    roots = [Path(r).expanduser().resolve() for r in (roots or _roots())]
    found: "list[Path]" = []
    seen: set = set()

    def walk(d: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            children = sorted(p for p in d.iterdir() if p.is_dir())
        except Exception:
            return
        for child in children:
            if child.name in _PRUNE_DIRS or child.is_symlink():
                continue
            if (child / ".git").exists():
                # repo boundary: record if gateable, then do NOT descend.
                if detect_stack(child) is not None:
                    rp = child.resolve()
                    if rp not in seen:
                        seen.add(rp)
                        found.append(child)
                continue
            walk(child, depth + 1)

    for root in roots:
        if root.is_dir():
            walk(root, 1)
    return found


def audit(roots=None) -> "list[RepoStatus]":
    """Classify every gateable repo under each root (any depth, see discover_repos)."""
    out = []
    for child in discover_repos(roots):
        cl = child / ".claude"
        if (cl / ".no-gate").is_file():
            status = "OPTED_OUT"
        elif has_runonstop_gate(child):
            status = "GATED"
        elif _manual_gate_reason(child):
            status = "MANUAL_GATE"      # runOnStop:false on purpose, reason stated
        elif (cl / "test-config.json").is_file():
            status = "CONFIG_NO_GATE"
        else:
            status = "PENDING"
        out.append(RepoStatus(name=child.name, path=child, status=status))
    return out


def _log_autoscaffold(root: Path, stack) -> None:
    try:
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parent))
        import usage_log
        usage_log.log_event("pg-init", event="SessionStart", outcome="success",
                            detail=f"pg-init:auto:{stack}"[:200], cwd=str(root))
    except Exception:
        pass


def maybe_autoscaffold(cwd) -> "ScaffoldResult | None":
    """SessionStart entry. FAIL-OPEN: never raises. Returns the result only when
    it actually scaffolded, else None."""
    try:
        ok, reason = qualifies(cwd)
        if not ok:
            if reason == "already gated":
                root = repo_root(cwd)
                added = pin_missing_rules(root) if root else []
                if added:
                    return ScaffoldResult(root=root, created=False, rules_added=added,
                                          reason="pinned", stack=detect_stack(root))
            return None
        res = scaffold(cwd, dry_run=False, force=False)
        if res.created:
            _log_autoscaffold(res.root, res.stack)
            return res
        return None
    except Exception:
        try:
            anomalies = Path.home() / ".claude" / "anomalies.log"
            anomalies.parent.mkdir(parents=True, exist_ok=True)
            with anomalies.open("a", encoding="utf-8") as f:
                f.write(f"pg-init maybe_autoscaffold error at {cwd}\n")
        except Exception:
            pass
        return None
