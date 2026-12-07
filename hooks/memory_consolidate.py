#!/usr/bin/env python3
"""memory_consolidate — Persistent Memory v3 (Phase 3): the evolution loop.

Sleep-time compute that runs a LOCAL model on evo over each scope store to
(1) dedupe near-identical facts, (2) detect supersession pairs, (3) mark stale
`project` facts, then applies the result DETERMINISTICALLY in Python:
  - mark the loser fact `status: superseded` + `valid_until: <today>` (never
    deletes a file, never rewrites a fact body),
  - point the winner's `supersedes:` at it,
  - regenerate MEMORY.md (active only) + MEMORY.index.json (all facts, by type),
  - auto-commit into a per-store git repo so every pass is `git revert`-able.

Design rules (match the house fail-open convention):
  - The model only ever PROPOSES. Python validates and applies. The model never
    writes files — so a hallucinated edit can't corrupt the store.
  - Category-aware: dedup/supersession only WITHIN one `type:`; `valid_until`
    auto-staleness only for `project` facts. user/feedback/reference are durable.
  - evo unreachable / bad response → no changes, exit 0 (fail open). This is an
    off-critical-path batch job; it must never damage a store on a bad day.

The bin shim `bin/memory-consolidate` imports main() from here.
Spec: docs/superpowers/archive/specs/2026-06-05-persistent-memory-v1-design.md (Phase 3)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import evo_slot  # noqa: E402
import memory_lib as ml  # noqa: E402

MODEL = os.environ.get("MEMORY_CONSOLIDATE_MODEL", "qwen3.6:27b")
# Generation is slow on a 27B model (~3 min/store observed); this is an
# off-critical-path batch job, so allow real headroom. Fail-open on timeout.
GEN_TIMEOUT_S = float(os.environ.get("MEMORY_CONSOLIDATE_TIMEOUT", "300"))
# Facts per model call. One prompt for a 416-fact store was ~60k tokens: the
# 27B call timed out (or Ollama silently truncated it) and the whole store read
# as "model unreachable" every week (found 2026-11-02). 40 facts ≈ 6k tokens.
CHUNK_SIZE = int(os.environ.get("MEMORY_CONSOLIDATE_CHUNK", "40"))
NUM_CTX = int(os.environ.get("MEMORY_CONSOLIDATE_NUM_CTX", "16384"))

PROMPT_TEMPLATE = """\
You are a memory librarian. Below are stored "facts" grouped by `type`. Find \
ONLY clear, high-confidence cases of the following, and return them as JSON.

Rules — read carefully:
- ONLY compare facts that share the same `type` heading. Never relate facts \
across types.
- "supersede": fact A is an OUTDATED version of fact B (B states the newer \
truth). Put the outdated one as "loser", the current one as "winner".
- "duplicate": two facts say essentially the SAME thing. Keep one ("keep"), \
drop the redundant one ("drop").
- "stale": a fact is simply no longer true and has NO replacement. Only ever \
propose this for facts under `type: project`.
- Be CONSERVATIVE. If unsure, leave it out. A wrong merge loses real memory. \
Empty arrays are the correct answer when nothing clearly qualifies.
- Use the exact `name` values shown. Do not invent names.

Return ONLY a JSON object with this shape (any array may be empty):
{{"supersede":[{{"loser":"<name>","winner":"<name>"}}],\
"duplicate":[{{"drop":"<name>","keep":"<name>"}}],\
"stale":[{{"name":"<name>"}}]}}

Facts:
{facts}
"""


# --- evo model call (FAIL OPEN, mirrors memory_lib.embed transport) ---------
def _chat_localhost(prompt: str, model: str) -> str | None:
    url = f"http://localhost:{ml.OLLAMA_PORT}/api/chat"
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False, "format": "json", "think": False,
        "options": {"temperature": 0, "num_ctx": NUM_CTX},
    }).encode()
    try:
        req = urllib.request.Request(
            url, data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=GEN_TIMEOUT_S) as resp:
            data = json.loads(resp.read().decode())
        content = (data.get("message") or {}).get("content")
        return content if isinstance(content, str) and content.strip() else None
    except Exception:
        return None


def _chat_ssh(prompt: str, model: str) -> str | None:
    """Reach evo's localhost-only Ollama over ssh — same transport as
    memory_lib's embedder. curl runs ON evo where :11434 is reachable."""
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False, "format": "json", "think": False,
        "options": {"temperature": 0, "num_ctx": NUM_CTX},
    })
    remote = (
        f"curl -s -m {int(GEN_TIMEOUT_S)} "
        f"http://localhost:{ml.OLLAMA_PORT}/api/chat "
        f"-H 'Content-Type: application/json' --data-binary @-"
    )
    try:
        proc = subprocess.run(
            ["ssh", "-T", "-o", "BatchMode=yes",
             "-o", f"ConnectTimeout={min(int(GEN_TIMEOUT_S), 15)}",
             ml.EVO_HOST, remote],
            input=payload, capture_output=True, text=True,
            timeout=GEN_TIMEOUT_S + 10,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        data = json.loads(proc.stdout)
        content = (data.get("message") or {}).get("content")
        return content if isinstance(content, str) and content.strip() else None
    except Exception:
        return None


def generate(prompt: str, model: str | None = None) -> str | None:
    """Ask the consolidation model for a JSON verdict. localhost (evo-native)
    then ssh (Mac). Returns the raw content string, or None on any failure."""
    model = model or MODEL
    if not prompt.strip():
        return None
    with evo_slot.slot("memory-consolidate", "background"):  # yield to interactive sessions
        return _chat_localhost(prompt, model) or _chat_ssh(prompt, model)


# --- prompt + response ------------------------------------------------------
def build_consolidation_prompt(active_facts: list[dict]) -> str:
    by_type: dict[str, list[dict]] = {}
    for f in active_facts:
        by_type.setdefault(f.get("type") or "other", []).append(f)
    sections: list[str] = []
    for t in sorted(by_type):
        sections.append(f"### type: {t}")
        for f in by_type[t]:
            body = " ".join((f.get("body") or "").split())[:400]
            sections.append(
                f"- name: {f['name']}\n"
                f"  description: {f.get('description', '')}\n"
                f"  body: {body}")
    return PROMPT_TEMPLATE.format(facts="\n".join(sections))


def parse_consolidation_response(text: str) -> dict:
    """Coerce a model response into a dict. Tolerates ```json fences and chatty
    preambles. Returns {} on anything unparseable. Never raises."""
    if not text or not text.strip():
        return {}
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\n?", "", s)
        s = re.sub(r"\n?```$", "", s).strip()
    for candidate in (s, _largest_brace_span(s)):
        if candidate is None:
            continue
        try:
            obj = json.loads(candidate)
        except Exception:
            continue
        return obj if isinstance(obj, dict) else {}
    return {}


def _largest_brace_span(s: str) -> str | None:
    a, b = s.find("{"), s.rfind("}")
    return s[a:b + 1] if (a != -1 and b != -1 and b > a) else None


# --- planning (pure; validates + makes the model's proposals safe) ----------
_COVER_STOP = {"the", "and", "for", "with", "that", "this", "when", "how", "why",
               "not", "use", "from", "into", "over", "only", "than", "then", "must",
               "should", "each", "its", "via", "per", "which", "what", "have", "has",
               "are", "was", "will", "your", "user", "claude", "memory"}
_COVER_RATIO = float(os.environ.get("MEMORY_CONSOLIDATE_COVER_RATIO", "0.5"))


def _cover_tokens(fact: dict) -> set:
    """Significant tokens of a fact (name + description + body)."""
    text = (f"{fact.get('name', '')} {fact.get('description', '')} "
            f"{fact.get('body', '')}").lower()
    return {w for w in re.findall(r"[a-z0-9_]+", text)
            if len(w) > 3 and w not in _COVER_STOP}


def _cover_ratio(loser: dict, winner: dict) -> float:
    """Fraction of the loser's significant tokens present in the winner. 1.0 if the
    loser has no significant tokens (nothing to lose)."""
    lt = _cover_tokens(loser)
    if not lt:
        return 1.0
    return len(lt & _cover_tokens(winner)) / len(lt)


def covers(loser: dict, winner: dict, min_ratio: float = 0.5) -> bool:
    """Deterministic info-loss guard: does the winner's content cover the loser's?
    The model PROPOSES a supersede; THIS decides. If the winner covers < min_ratio of
    the loser's tokens, superseding would lose information → reject the consolidation."""
    return _cover_ratio(loser, winner) >= min_ratio


def plan_changes(active_facts: list[dict], proposals: dict, today: date) -> dict:
    """Turn raw model proposals into a validated, category-aware change plan.
    Drops anything cross-type, self-referential, unknown, or (for stale) not a
    `project` fact. Pure — no side effects."""
    by_name = {f["name"]: f for f in active_facts}
    raw_pairs: list[dict] = []
    raw_stale: list[dict] = []
    skipped: list[dict] = []
    claimed: set[str] = set()  # a fact can only be marked dead once

    def _pair(loser, winner, kind):
        if not isinstance(loser, str) or not isinstance(winner, str):
            skipped.append({"kind": kind, "reason": "non-string name"})
            return
        if loser not in by_name or winner not in by_name:
            skipped.append({"loser": loser, "winner": winner,
                            "reason": "unknown name"})
            return
        if loser == winner:
            skipped.append({"loser": loser, "winner": winner, "reason": "self"})
            return
        if by_name[loser].get("type") != by_name[winner].get("type"):
            skipped.append({"loser": loser, "winner": winner,
                            "reason": "cross-type — not comparable"})
            return
        ratio = _cover_ratio(by_name[loser], by_name[winner])
        if ratio < _COVER_RATIO:  # deterministic info-loss guard (gates the model)
            skipped.append({"loser": loser, "winner": winner,
                            "reason": f"info-loss guard: winner covers only "
                                      f"{ratio:.0%} of loser (< {_COVER_RATIO:.0%})"})
            return
        if loser in claimed:
            return
        claimed.add(loser)
        raw_pairs.append({"loser": loser, "winner": winner,
                          "type": by_name[loser].get("type")})

    for p in _as_list(proposals.get("supersede")):
        if isinstance(p, dict):
            _pair(p.get("loser"), p.get("winner"), "supersede")
    for p in _as_list(proposals.get("duplicate")):
        if isinstance(p, dict):
            _pair(p.get("drop"), p.get("keep"), "duplicate")
    for p in _as_list(proposals.get("stale")):
        name = p.get("name") if isinstance(p, dict) else None
        if not isinstance(name, str) or name not in by_name:
            skipped.append({"name": name, "reason": "unknown name"})
            continue
        if by_name[name].get("type") != "project":
            skipped.append({"name": name,
                            "reason": "stale only for project type"})
            continue
        if name in claimed:
            continue
        claimed.add(name)
        raw_stale.append({"name": name, "type": "project"})

    # Keep the supersession graph a clean forest: no fact may be both a winner
    # (the surviving "newer truth") and dead (a loser or stale-marked) in one
    # pass. A chain like {a→b, b→c} would otherwise leave b superseded *and*
    # claiming to supersede a. Drop the whole conflicting chain; a later pass
    # can resolve it once the store has settled.
    winners = {p["winner"] for p in raw_pairs}
    dead = {p["loser"] for p in raw_pairs} | {s["name"] for s in raw_stale}
    conflict = winners & dead
    supersede: list[dict] = []
    for p in raw_pairs:
        if p["loser"] in conflict or p["winner"] in conflict:
            skipped.append({**p, "reason": "chain — fact is both winner and dead"})
        else:
            supersede.append(p)
    stale: list[dict] = []
    for s in raw_stale:
        if s["name"] in conflict:
            skipped.append({**s, "reason": "chain — fact is both winner and dead"})
        else:
            stale.append(s)

    return {"supersede": supersede, "stale": stale, "skipped": skipped}


def _as_list(v):
    return v if isinstance(v, list) else []


# --- frontmatter editing (pure string op) -----------------------------------
def set_frontmatter_fields(text: str, updates: dict) -> str:
    """Return `text` with the given top-level frontmatter fields set. Replaces
    an existing key in place (preserving indentation); inserts a new key right
    after the `name:` line. Leaves the body untouched. No frontmatter → no-op."""
    if not text.startswith("---"):
        return text
    end = text.find("---", 3)
    if end == -1:
        return text
    head, fm, tail = text[:3], text[3:end], text[end:]
    nl = "\r\n" if "\r\n" in text else "\n"  # preserve the file's line endings
    lines = fm.split(nl)
    remaining = dict(updates)
    out: list[str] = []
    for ln in lines:
        m = re.match(r"^(\s*)([A-Za-z_][A-Za-z0-9_]*):", ln)
        if m and m.group(2) in remaining:
            out.append(f"{m.group(1)}{m.group(2)}: {remaining.pop(m.group(2))}")
        else:
            out.append(ln)
    if remaining:
        insert_at = next((i + 1 for i, ln in enumerate(out)
                          if re.match(r"^name:", ln)), 1 if out and out[0] == "" else 0)
        ins = [f"{k}: {v}" for k, v in remaining.items()]
        out = out[:insert_at] + ins + out[insert_at:]
    return head + nl.join(out) + tail


def _mark_superseded(path: Path, today_s: str) -> None:
    text = path.read_text(encoding="utf-8")
    path.write_text(set_frontmatter_fields(
        text, {"status": "superseded", "valid_until": today_s}), encoding="utf-8")


def _add_supersedes(path: Path, losers: list[str]) -> None:
    text = path.read_text(encoding="utf-8")
    cur = ml.parse_frontmatter(text)["supersedes"]
    names = [x.strip() for x in cur.split(",") if x.strip()]
    for l in losers:
        if l not in names:
            names.append(l)
    path.write_text(set_frontmatter_fields(
        text, {"supersedes": ", ".join(names)}), encoding="utf-8")


# --- apply + index ----------------------------------------------------------
def apply_plan(memory_dir: Path, all_facts: list[dict], plan: dict,
               today: date) -> dict:
    """Apply a validated plan to the store. Marks losers/stale superseded and
    records winners' `supersedes:`. NEVER deletes a file or rewrites a body.

    Per-file resilient: a single unwritable/unreadable fact is recorded in
    `failed` and skipped — it never aborts the pass, so the index + commit still
    capture every file that succeeded (the recovery contract stays intact)."""
    path_by_name = {f["name"]: Path(f["path"]) for f in all_facts}
    today_s = today.isoformat()
    superseded: list[str] = []
    failed: list[dict] = []
    winners: dict[str, list[str]] = {}
    for s in plan.get("supersede", []):
        loser, winner = s["loser"], s["winner"]
        if loser not in path_by_name:
            continue
        try:
            _mark_superseded(path_by_name[loser], today_s)
        except Exception as e:
            failed.append({"name": loser, "reason": f"write failed: {e}"})
            continue
        superseded.append(loser)
        winners.setdefault(winner, []).append(loser)
    for winner, losers in winners.items():
        if winner not in path_by_name:
            continue
        try:
            _add_supersedes(path_by_name[winner], losers)
        except Exception as e:
            failed.append({"name": winner, "reason": f"supersedes write failed: {e}"})
    stale: list[str] = []
    for s in plan.get("stale", []):
        name = s["name"]
        if name not in path_by_name:
            continue
        try:
            _mark_superseded(path_by_name[name], today_s)
        except Exception as e:
            failed.append({"name": name, "reason": f"write failed: {e}"})
            continue
        stale.append(name)
    return {"superseded": superseded, "stale": stale, "failed": failed,
            "skipped": plan.get("skipped", []), "commit": None}


_TYPE_ORDER = ["user", "feedback", "project", "reference"]


def _ordered_types(present: list[str]) -> list[str]:
    known = [t for t in _TYPE_ORDER if t in present]
    extra = sorted(t for t in present if t not in _TYPE_ORDER)
    return known + extra


def regenerate_index(memory_dir: Path, facts: list[dict],
                     today: date | None = None) -> None:
    """Regenerate MEMORY.md (active facts only, by type) and MEMORY.index.json
    (ALL facts incl. superseded, for audit). JSON per Anthropic's 'the model
    won't corrupt JSON' guidance."""
    today = today or date.today()
    active = [f for f in facts if ml.is_active(f, today)]

    groups: dict[str, list[dict]] = {}
    for f in active:
        groups.setdefault(f.get("type") or "other", []).append(f)
    md = ["# MEMORY.md", "",
          "_Auto-generated by `memory-consolidate`. Active facts only; "
          "superseded/expired facts are retained in their files and in "
          "MEMORY.index.json._", ""]
    for t in _ordered_types(list(groups)):
        md.append(f"## {t}")
        for f in sorted(groups[t], key=lambda x: x["name"]):
            desc = f.get("description", "")
            desc = desc[:100] + ("…" if len(desc) > 100 else "")
            tail = f" — {desc}" if desc else ""
            md.append(f"- [{f['name']}]({f['filename']}){tail}")
        md.append("")
    (memory_dir / "MEMORY.md").write_text("\n".join(md), encoding="utf-8")

    all_groups: dict[str, list[dict]] = {}
    for f in facts:
        all_groups.setdefault(f.get("type") or "other", []).append({
            "name": f["name"], "filename": f["filename"], "type": f.get("type", ""),
            "status": f.get("status", "active"), "supersedes": f.get("supersedes", ""),
            "valid_until": f.get("valid_until", ""), "description": f.get("description", ""),
        })
    index = {"generated": today.isoformat(), "scope": memory_dir.parent.name,
             "by_type": all_groups}
    (memory_dir / "MEMORY.index.json").write_text(
        json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8")


# --- git (per-store; idempotent init + auto-commit) -------------------------
def _git(memory_dir: Path, *args, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(memory_dir), *args],
                          capture_output=True, text=True, check=check)


def git_autocommit(memory_dir: Path, message: str) -> str | None:
    """Ensure the store is a git repo (idempotent), gitignore the embedding
    cache, then commit all changes. Returns the short hash, or None if there
    was nothing to commit / git is unavailable. Never raises."""
    mem = Path(memory_dir)
    try:
        if not (mem / ".git").is_dir():
            _git(mem, "init", "-q", "-b", "main", check=True)
        gi = mem / ".gitignore"
        existing = gi.read_text().splitlines() if gi.exists() else []
        if ".embeddings.json" not in existing:
            existing.append(".embeddings.json")
            gi.write_text("\n".join(existing) + "\n", encoding="utf-8")
        _git(mem, "add", "-A", check=True)
        if not _git(mem, "status", "--porcelain").stdout.strip():
            return None
        r = _git(mem, "-c", "user.name=memory-consolidate",
                 "-c", "user.email=memory-consolidate@localhost",
                 "commit", "-q", "-m", message)
        if r.returncode != 0:
            return None
        h = _git(mem, "rev-parse", "--short", "HEAD")
        return h.stdout.strip() or None
    except Exception:
        return None


def _commit_message(memory_dir: Path, summary: dict) -> str:
    n_sup = len(summary.get("superseded", []))
    n_stale = len(summary.get("stale", []))
    return (f"memory-consolidate: {memory_dir.parent.name} — "
            f"{n_sup} superseded, {n_stale} stale-marked")


# --- orchestration ----------------------------------------------------------
def _chunks(active_facts: list[dict], size: int) -> list[list[dict]]:
    """Group by type (the model only pairs within a type anyway), then split
    each group into ≤size pieces so no single prompt outgrows the model."""
    by_type: dict[str, list[dict]] = {}
    for f in active_facts:
        by_type.setdefault(f.get("type") or "other", []).append(f)
    out: list[list[dict]] = []
    for t in sorted(by_type):
        group = by_type[t]
        for i in range(0, len(group), max(1, size)):
            out.append(group[i:i + size])
    return out


def _merge_proposals(parts: list[dict]) -> dict:
    merged: dict = {}
    for p in parts:
        for k, v in (p or {}).items():
            if isinstance(v, list):
                merged.setdefault(k, []).extend(v)
    return merged


def consolidate_store(memory_dir: Path, today: date | None = None,
                      apply: bool = True, model: str | None = None,
                      chunk_size: int | None = None) -> dict:
    """Run one store through the loop. Statuses: empty / no-model / dry-run /
    applied. Fail-open: a model failure leaves the store untouched. Large
    stores are consolidated in per-type chunks (CHUNK_SIZE) and the proposals
    merged; only if EVERY chunk fails is the store reported no-model."""
    today = today or date.today()
    mem = Path(memory_dir)
    all_facts = ml.list_facts(mem)
    active = [f for f in all_facts if ml.is_active(f, today)]
    if not active:
        return {"status": "empty", "store": str(mem)}

    parts: list[dict] = []
    failed = 0
    for chunk in _chunks(active, chunk_size or CHUNK_SIZE):
        raw = generate(build_consolidation_prompt(chunk), model=model)
        if raw is None:
            failed += 1
            continue
        parts.append(parse_consolidation_response(raw))
    if not parts:
        return {"status": "no-model", "store": str(mem)}

    plan = plan_changes(active, _merge_proposals(parts), today)
    plan["chunks_failed"] = failed
    if not apply:
        return {"status": "dry-run", "store": str(mem), "plan": plan}

    # Apply is fail-open as a whole: any unexpected error leaves whatever was
    # written committed (or nothing), returns an error status, and never raises
    # — so the per-store loop and the process exit stay clean.
    try:
        summary = apply_plan(mem, all_facts, plan, today)
        regenerate_index(mem, ml.list_facts(mem), today)
        summary["commit"] = git_autocommit(mem, _commit_message(mem, summary))
        return {"status": "applied", "store": str(mem),
                "summary": summary, "plan": plan}
    except Exception as e:
        return {"status": "error", "store": str(mem), "error": str(e), "plan": plan}


def discover_stores(include_legacy: bool = False) -> list[Path]:
    """Canonical scope stores by default: _global + every _repo-*. With
    include_legacy, also any other projects/<slug>/memory store."""
    base = ml.PROJECTS_BASE
    out: list[Path] = []
    g = ml.global_memory_dir()
    if g.is_dir():
        out.append(g)
    try:
        for d in sorted(base.glob(ml.REPO_SLUG_PREFIX + "*")):
            m = d / "memory"
            if m.is_dir():
                out.append(m)
        if include_legacy:
            for d in sorted(base.iterdir()):
                if d.name == ml.GLOBAL_SLUG or d.name.startswith(ml.REPO_SLUG_PREFIX):
                    continue
                m = d / "memory"
                if m.is_dir():
                    out.append(m)
    except Exception:
        pass
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="memory-consolidate",
        description="Phase-3 memory evolution loop (dedupe/supersede/stale).")
    ap.add_argument("--dry-run", action="store_true",
                    help="propose changes only; write nothing, commit nothing")
    ap.add_argument("--store", type=str, default=None,
                    help="run a single memory dir instead of all scope stores")
    ap.add_argument("--all", action="store_true",
                    help="also include legacy cwd-slug stores")
    ap.add_argument("--model", type=str, default=None,
                    help=f"override the evo model (default {MODEL})")
    args = ap.parse_args(argv)

    if args.store:
        stores = [Path(args.store).expanduser()]
    else:
        stores = discover_stores(include_legacy=args.all)

    if not stores:
        print("memory-consolidate: no stores found.")
        return 0

    print(f"memory-consolidate: model={args.model or MODEL} "
          f"mode={'dry-run' if args.dry_run else 'apply'} "
          f"stores={len(stores)}\n")
    for mem in stores:
        try:
            res = consolidate_store(mem, apply=not args.dry_run, model=args.model)
        except Exception as e:  # one bad store must not abort the rest
            res = {"status": "error", "store": str(mem), "error": str(e)}
        _print_store_result(res)
    return 0  # fail-open: never non-zero on a bad model day


def _print_store_result(res: dict) -> None:
    label = Path(res["store"]).parent.name
    status = res["status"]
    if status in ("empty", "no-model"):
        note = "no active facts" if status == "empty" else "model unreachable (no changes)"
        print(f"• {label}: {note}")
        return
    if status == "error":
        print(f"• {label}: ERROR — {res.get('error', 'unknown')} (no further changes)")
        return
    plan = res.get("plan", {})
    sup = plan.get("supersede", [])
    stale = plan.get("stale", [])
    skipped = plan.get("skipped", [])
    if status == "dry-run":
        print(f"• {label}: PROPOSED — {len(sup)} supersede, {len(stale)} stale, "
              f"{len(skipped)} skipped")
    else:
        summary = res.get("summary", {})
        commit = summary.get("commit")
        failed = summary.get("failed", [])
        fail_note = f", {len(failed)} write-failed" if failed else ""
        print(f"• {label}: APPLIED — {len(sup)} superseded, {len(stale)} stale-marked"
              + fail_note
              + (f" (commit {commit})" if commit else " (no commit — nothing changed)"))
    for s in sup:
        print(f"    supersede: {s['loser']}  ⟵  {s['winner']}  [{s['type']}]")
    for s in stale:
        print(f"    stale:     {s['name']}  [project]")


if __name__ == "__main__":
    sys.exit(main())
