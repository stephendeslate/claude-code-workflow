#!/usr/bin/env python3
"""
memory_lib — shared helpers for file-memory recall (Persistent Memory v1).

Backs two hooks:
  - session-start.py  (Tier 1a): inject the merged MEMORY.md index as an
    always-on, offline floor. Pure stdlib, no network.
  - memory-recall.py  (Tier 1b): UserPromptSubmit semantic recall — embed the
    prompt via evo's local Ollama (nomic-embed-text), rank stored facts,
    inject top-K. Network-dependent, FAILS OPEN.

Design rules (match the house fail-open convention used by lfetch/websearch):
  - Memory recall is NEVER on the critical path. Any error → return empty /
    None, never raise, never block, never delay beyond a short timeout.
  - evo's Ollama binds localhost-only, so from the Mac we reach it over ssh
    (the same transport ltool-forward uses). On evo we hit localhost directly.

Spec: docs/superpowers/archive/specs/2026-06-05-persistent-memory-v1-design.md
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import subprocess
import urllib.request
from pathlib import Path

# --- config (all env-overridable) -------------------------------------------
EMBED_MODEL = os.environ.get("MEMORY_EMBED_MODEL", "nomic-embed-text")
OLLAMA_PORT = os.environ.get("MEMORY_OLLAMA_PORT", "11434")
# ssh target for the Ollama box; matches ltool-forward's default. Use the
# canonical `dev@evo-x2` account, NOT the bare `evo` alias (which is `stephen`).
EVO_HOST = os.environ.get("MEMORY_EVO_HOST", os.environ.get("LTOOL_EVO_HOST", "dev@evo-x2"))
EMBED_TIMEOUT_S = float(os.environ.get("MEMORY_EMBED_TIMEOUT", "6"))
# nomic-embed-text v1.5 task prefixes improve asymmetric retrieval quality.
DOC_PREFIX = "search_document: "
QUERY_PREFIX = "search_query: "
# Max chars of a fact's body folded into its embedding text.
MAX_EMBED_CHARS = 2000


# --- store resolution -------------------------------------------------------
def slug_for_cwd(cwd: Path) -> str:
    """Mirror Claude Code's projects-slug convention (same as session-start)."""
    return "-" + str(Path(cwd).resolve()).strip("/").replace("/", "-")


def memory_dir_for_cwd(cwd: Path) -> Path:
    """The per-cwd-slug memory store (legacy/fallback scope)."""
    return Path.home() / ".claude" / "projects" / slug_for_cwd(cwd) / "memory"


# --- Phase 2: scopes (global + canonical-project + legacy fallback) ---------
# Stores live under ~/.claude/projects/<reserved-slug>/memory so backup-memory
# (which iterates projects/*/memory) covers them with no extra wiring.
PROJECTS_BASE = Path.home() / ".claude" / "projects"
GLOBAL_SLUG = "_global"          # cross-project facts (type user|feedback)
REPO_SLUG_PREFIX = "_repo-"      # canonical per-repo store, git-remote keyed


def _slugify(s: str) -> str:
    """Lowercase; non-alphanumeric runs → single '-'; trim. Filesystem-safe."""
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", s.lower())).strip("-")


def normalize_remote(url: str) -> str | None:
    """Map a git remote URL to a stable canonical id (host-owner-repo),
    identical across scp-style, ssh://, and https forms. None if unparseable.

    git@github.com:sjd-labs/client-app.git   -> github-com-sjd-labs-client-app
    https://github.com/sjd-labs/client-app   -> github-com-sjd-labs-client-app
    ssh://git@github.com/sjd-labs/client-app -> github-com-sjd-labs-client-app
    """
    if not url:
        return None
    u = url.strip()
    if u.endswith(".git"):
        u = u[:-4]
    host = path = ""
    m = re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://(?:[^@/]+@)?([^/]+)/(.+)$", u)  # scheme://
    if m:
        host, path = m.group(1), m.group(2)
    else:
        m = re.match(r"^(?:[^@]+@)?([^:/]+):(.+)$", u)  # scp-style git@host:owner/repo
        if m:
            host, path = m.group(1), m.group(2)
        else:
            return None
    # Normalize the host: drop any leftover user@ and a trailing :port, so
    # ported and non-ported URLs for the same repo collapse to one id.
    host = re.sub(r":\d+$", "", host.split("@")[-1])
    slug = _slugify(f"{host}-{path}")
    return slug or None


def canonical_repo_id(cwd: Path) -> str | None:
    """Canonical id for the repo containing cwd, from origin's remote URL.
    None when cwd is not a git repo / has no origin. Never raises."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=3,
        )
        if proc.returncode != 0:
            return None
        return normalize_remote(proc.stdout)
    except Exception:
        return None


def global_memory_dir() -> Path:
    return PROJECTS_BASE / GLOBAL_SLUG / "memory"


def repo_memory_dir(canon: str) -> Path:
    return PROJECTS_BASE / (REPO_SLUG_PREFIX + canon) / "memory"


def resolve_scopes(cwd: Path) -> list[dict]:
    """Ordered scopes to consult for recall, highest-precedence first:
    global → canonical-project (if resolvable) → legacy cwd-slug fallback.
    Each: {"dir": Path, "label": str}. Dedup is the caller's job (first wins)."""
    scopes: list[dict] = [{"dir": global_memory_dir(), "label": "global"}]
    canon = canonical_repo_id(cwd)
    if canon:
        scopes.append({"dir": repo_memory_dir(canon), "label": f"project:{canon}"})
    legacy = memory_dir_for_cwd(cwd)
    # Avoid listing the same physical dir twice.
    if all(s["dir"].resolve() != legacy.resolve() for s in scopes):
        scopes.append({"dir": legacy, "label": "legacy"})
    return scopes


def write_targets(cwd: Path) -> dict:
    """Where NEW memory should be written, by kind. project=None when cwd
    isn't a resolvable git repo (then fall back to the legacy store)."""
    canon = canonical_repo_id(cwd)
    return {
        "global": global_memory_dir(),
        "project": repo_memory_dir(canon) if canon else None,
        "fallback": memory_dir_for_cwd(cwd),
        "canonical_id": canon,
    }


def list_facts_merged(cwd: Path) -> list[dict]:
    """Deduped facts across all scopes, each tagged with its scope label.
    Offline (no embeddings) — backs the Tier 1a session-start index floor."""
    seen: set[str] = set()
    out: list[dict] = []
    for sc in resolve_scopes(cwd):
        for f in list_facts(sc["dir"]):
            if not is_active(f):  # Phase 3: hide superseded/expired from recall
                continue
            if f["name"] in seen:
                continue
            seen.add(f["name"])
            f = dict(f)
            f["scope"] = sc["label"]
            out.append(f)
    return out


def recall_corpus(cwd: Path) -> tuple[list[dict], dict[str, list[float]]]:
    """Merged, deduped facts across all scopes + their embeddings. First scope
    wins on name collision, so a migrated fact in global/canonical shadows its
    legacy duplicate. ALL scopes' stale facts are embedded in ONE batched call
    (bounds the worst-case latency to a single round-trip, not one per scope).
    Returns (facts, name→vec); name→vec empty if embedding unavailable (callers
    fail open). Never raises."""
    plans: list[dict] = []
    all_stale: list[tuple[int, dict, str]] = []
    for i, sc in enumerate(resolve_scopes(cwd)):
        # Phase 3: never embed or rank superseded/expired facts.
        facts = [f for f in list_facts(sc["dir"]) if is_active(f)]
        cache_path, cache_facts = _load_cache(sc["dir"])
        hits, stale = _split_cached(facts, cache_facts)
        plans.append({"sc": sc, "facts": facts, "cache_path": cache_path,
                      "cache_facts": cache_facts, "hits": hits})
        for f, h in stale:
            all_stale.append((i, f, h))

    if all_stale:
        vecs = embed([DOC_PREFIX + embed_text_for_fact(f) for _, f, _ in all_stale])
        if vecs is not None:
            for (i, f, h), v in zip(all_stale, vecs):
                plans[i]["hits"][f["name"]] = v
                plans[i]["cache_facts"][f["name"]] = {"hash": h, "vec": v}
            stale_scopes = {i for i, _, _ in all_stale}
            for i, p in enumerate(plans):
                live = {f["name"] for f in p["facts"]}
                if i in stale_scopes or any(k not in live for k in p["cache_facts"]):
                    _write_cache(p["cache_path"], p["cache_facts"], live)

    seen: set[str] = set()
    facts_out: list[dict] = []
    name_to_vec: dict[str, list[float]] = {}
    for p in plans:
        for f in p["facts"]:
            name = f["name"]
            if name in seen:
                continue
            seen.add(name)
            f = dict(f)
            f["scope"] = p["sc"]["label"]
            facts_out.append(f)
            if name in p["hits"]:
                name_to_vec[name] = p["hits"][name]
    return facts_out, name_to_vec


# --- frontmatter + fact loading (pure stdlib) -------------------------------
def parse_frontmatter(text: str) -> dict:
    """Best-effort YAML frontmatter → {name, description, type, status,
    supersedes, valid_until}. Never raises.

    `status`/`supersedes`/`valid_until` are the Phase-3 bi-temporal fields
    (Zep's idea, 3 fields). `status` defaults to "active" so every pre-Phase-3
    fact is treated as active without migration."""
    out = {"name": "", "description": "", "type": "",
           "status": "active", "supersedes": "", "valid_until": "",
           "verified": "", "volatility": ""}
    if not text.startswith("---"):
        return out
    end = text.find("---", 3)
    if end == -1:
        return out
    fm = text[3:end]
    m = re.search(r"^name:\s*(.+)$", fm, re.MULTILINE)
    if m:
        out["name"] = m.group(1).strip().strip('"').strip("'")
    m = re.search(r"^description:\s*(.+?)(?=^\w+:|\Z)", fm, re.MULTILINE | re.DOTALL)
    if m:
        out["description"] = " ".join(m.group(1).strip().strip('"').strip("'").split())
    m = re.search(r"^\s*type:\s*(\w+)", fm, re.MULTILINE)
    if m:
        out["type"] = m.group(1).strip()
    # Bi-temporal fields (tolerate top-level or indented-under-metadata).
    m = re.search(r"^\s*status:\s*(\w+)", fm, re.MULTILINE)
    if m:
        out["status"] = m.group(1).strip().lower()
    m = re.search(r"^\s*supersedes:\s*(.+)$", fm, re.MULTILINE)
    if m:
        out["supersedes"] = m.group(1).strip().strip('"').strip("'")
    m = re.search(r"^\s*valid_until:\s*(.+)$", fm, re.MULTILINE)
    if m:
        out["valid_until"] = m.group(1).strip().strip('"').strip("'")
    # Anti-staleness fields (tolerate top-level or indented-under-metadata).
    # `verified` = ISO date the fact was last checked against source-of-truth;
    # `volatility` = high|low — only high-volatility facts are staleness-tracked.
    m = re.search(r"^\s*verified:\s*(.+)$", fm, re.MULTILINE)
    if m:
        out["verified"] = m.group(1).strip().strip('"').strip("'")
    m = re.search(r"^\s*volatility:\s*(\w+)", fm, re.MULTILINE)
    if m:
        out["volatility"] = m.group(1).strip().lower()
    return out


def is_active(fact: dict, today=None) -> bool:
    """Whether a fact should be surfaced by recall. False if explicitly
    superseded, or if its `valid_until` date has passed. Fail-safe toward
    RETENTION: a missing/unparseable date never drops a fact. Never raises."""
    try:
        if str(fact.get("status", "active")).strip().lower() == "superseded":
            return False
        vu = str(fact.get("valid_until", "")).strip()
        if vu:
            if today is None:
                today = dt.date.today()
            try:
                expires = dt.date.fromisoformat(vu)
            except Exception:
                return True  # unparseable → keep (don't silently drop)
            if expires < today:
                return False
    except Exception:
        return True
    return True


def stale_facts(facts, today=None, ttl_days=None) -> list[dict]:
    """High-volatility facts overdue for re-verification against source-of-truth.

    A fact is stale iff `volatility == "high"` AND its `verified` date is
    missing, unparseable, or older than `ttl_days`. Low/unset volatility is
    NEVER stale — so the 70+ existing un-stamped memories don't all flag; only
    facts explicitly opted into staleness-tracking are surfaced. This is a
    NUDGE (re-ground-or-prune), not a drop: fail toward FLAGGING (surfacing an
    extra item is cheap; missing a rotted code-state claim is the failure mode
    this prevents). Pure, offline, never raises.

    TTL default 14d, override via MEMORY_STALE_TTL_DAYS."""
    out: list[dict] = []
    try:
        if ttl_days is None:
            try:
                ttl_days = int(os.environ.get("MEMORY_STALE_TTL_DAYS", "14"))
            except Exception:
                ttl_days = 14
        if today is None:
            today = dt.date.today()
        for f in facts:
            try:
                if not isinstance(f, dict):
                    continue
                if str(f.get("volatility", "")).strip().lower() != "high":
                    continue
                v = str(f.get("verified", "")).strip()
                if not v:
                    out.append(f)            # high-volatility, never stamped
                    continue
                # Tolerate an inline YAML comment and an accidental datetime
                # form: take the leading bare date token (YYYY-MM-DD). Without
                # this a fresh `verified: 2026-06-05  # note` would parse-fail
                # and flag as stale — failing toward NOISE, the opposite of the
                # intent. (valid_until has the same regex but fails safe.)
                token = v.split("#", 1)[0].strip().split()[0].split("T")[0]
                try:
                    vd = dt.date.fromisoformat(token)
                except Exception:
                    out.append(f)            # high-volatility, broken date
                    continue
                if (today - vd).days > ttl_days:
                    out.append(f)
            except Exception:
                continue
    except Exception:
        return out
    return out


def _body_after_frontmatter(text: str) -> str:
    if text.startswith("---"):
        end = text.find("---", 3)
        if end != -1:
            return text[end + 3:].strip()
    return text.strip()


def list_facts(memory_dir: Path) -> list[dict]:
    """All memory fact files (excluding the MEMORY.md index), with parsed
    frontmatter + body. Returns [] for a missing/empty store. Never raises."""
    facts: list[dict] = []
    try:
        if not memory_dir.is_dir():
            return facts
        for p in sorted(memory_dir.glob("*.md")):
            if p.name == "MEMORY.md":
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            fm = parse_frontmatter(text)
            facts.append({
                "name": fm["name"] or p.stem,
                "path": str(p),
                "filename": p.name,
                "description": fm["description"],
                "type": fm["type"],
                "status": fm["status"],
                "supersedes": fm["supersedes"],
                "valid_until": fm["valid_until"],
                "verified": fm["verified"],
                "volatility": fm["volatility"],
                "body": _body_after_frontmatter(text),
            })
    except Exception:
        return facts
    return facts


def read_index(memory_dir: Path) -> str | None:
    """Contents of MEMORY.md, or None. Never raises."""
    try:
        idx = memory_dir / "MEMORY.md"
        if idx.is_file():
            return idx.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        pass
    return None


def embed_text_for_fact(fact: dict) -> str:
    """The text we embed for a fact: name + description + truncated body."""
    parts = [fact.get("name", ""), fact.get("description", ""), fact.get("body", "")]
    joined = "\n".join(p for p in parts if p)
    return joined[:MAX_EMBED_CHARS]


# --- embeddings (network; FAIL OPEN) ----------------------------------------
def _embed_localhost(texts: list[str]) -> list[list[float]] | None:
    """Try the local Ollama (works on the evo box itself). Fast-fails on the
    Mac (connection refused), so it's a cheap probe before the ssh path."""
    url = f"http://localhost:{OLLAMA_PORT}/api/embed"
    payload = json.dumps({"model": EMBED_MODEL, "input": texts}).encode()
    try:
        req = urllib.request.Request(url, data=payload,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=EMBED_TIMEOUT_S) as resp:
            data = json.loads(resp.read().decode())
        embs = data.get("embeddings")
        if isinstance(embs, list) and len(embs) == len(texts):
            return embs
    except Exception:
        return None
    return None


def _embed_ssh(texts: list[str]) -> list[list[float]] | None:
    """Reach evo's localhost-only Ollama over ssh — same transport as
    ltool-forward. curl runs ON evo where :11434 is reachable."""
    payload = json.dumps({"model": EMBED_MODEL, "input": texts})
    remote = (
        f"curl -s -m {int(EMBED_TIMEOUT_S)} "
        f"http://localhost:{OLLAMA_PORT}/api/embed "
        f"-H 'Content-Type: application/json' --data-binary @-"
    )
    try:
        proc = subprocess.run(
            ["ssh", "-T", "-o", "BatchMode=yes",
             "-o", f"ConnectTimeout={int(EMBED_TIMEOUT_S)}", EVO_HOST, remote],
            input=payload, capture_output=True, text=True,
            timeout=EMBED_TIMEOUT_S + 5,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        data = json.loads(proc.stdout)
        embs = data.get("embeddings")
        if isinstance(embs, list) and len(embs) == len(texts):
            return embs
    except Exception:
        return None
    return None


def embed(texts: list[str]) -> list[list[float]] | None:
    """Embed a batch of texts. Tries localhost (evo-native), then ssh (Mac).
    Returns None on any failure — callers MUST treat None as 'no recall'."""
    if not texts:
        return []
    return _embed_localhost(texts) or _embed_ssh(texts)


# --- cosine + ranking -------------------------------------------------------
def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _fact_hash(fact: dict) -> str:
    h = hashlib.sha256()
    h.update(EMBED_MODEL.encode())
    h.update(DOC_PREFIX.encode())
    h.update(embed_text_for_fact(fact).encode("utf-8", errors="replace"))
    return h.hexdigest()


def _load_cache(memory_dir: Path) -> tuple[Path, dict]:
    """Return (cache_path, cache_facts). Model-mismatch or corrupt → empty."""
    cache_path = memory_dir / ".embeddings.json"
    cache: dict = {}
    try:
        if cache_path.is_file():
            cache = json.loads(cache_path.read_text())
    except Exception:
        cache = {}
    if cache.get("model") != EMBED_MODEL:
        return cache_path, {}
    return cache_path, cache.get("facts", {})


def _split_cached(facts: list[dict], cache_facts: dict
                  ) -> tuple[dict[str, list[float]], list[tuple[dict, str]]]:
    """Partition facts into (cache hits {name:vec}, stale [(fact, hash)])."""
    hits: dict[str, list[float]] = {}
    stale: list[tuple[dict, str]] = []
    for f in facts:
        h = _fact_hash(f)
        hit = cache_facts.get(f["name"])
        if hit and hit.get("hash") == h and isinstance(hit.get("vec"), list):
            hits[f["name"]] = hit["vec"]
        else:
            stale.append((f, h))
    return hits, stale


def _write_cache(cache_path: Path, cache_facts: dict, live: set[str]) -> None:
    """Persist cache, pruning entries for facts no longer present. Best-effort."""
    pruned = {k: v for k, v in cache_facts.items() if k in live}
    try:
        cache_path.write_text(json.dumps({"model": EMBED_MODEL, "facts": pruned}))
    except Exception:
        pass


def embed_facts(memory_dir: Path, facts: list[dict]) -> dict[str, list[float]]:
    """Return {fact_name: vec}, using a content-hash cache (.embeddings.json)
    so only new/changed facts are re-embedded — in ONE batched call. Returns
    {} (or cached-only) if embedding is unavailable. Never raises."""
    if not facts:
        return {}
    cache_path, cache_facts = _load_cache(memory_dir)
    result, stale = _split_cached(facts, cache_facts)
    if stale:
        vecs = embed([DOC_PREFIX + embed_text_for_fact(f) for f, _ in stale])
        if vecs is None:
            return result  # cached-only; leave cache file untouched
        for (f, h), v in zip(stale, vecs):
            result[f["name"]] = v
            cache_facts[f["name"]] = {"hash": h, "vec": v}
    live = {f["name"] for f in facts}
    if stale or any(k not in live for k in cache_facts):
        _write_cache(cache_path, cache_facts, live)
    return result


def rank(query_vec: list[float], name_to_vec: dict[str, list[float]],
         k: int) -> list[tuple[str, float]]:
    scored = [(name, cosine(query_vec, vec)) for name, vec in name_to_vec.items()]
    scored.sort(key=lambda t: t[1], reverse=True)
    return scored[:k]


def embed_query(prompt: str) -> list[float] | None:
    if not prompt.strip():
        return None  # don't spend a round-trip on a degenerate query
    vecs = embed([QUERY_PREFIX + prompt])
    if not vecs:
        return None
    return vecs[0]
