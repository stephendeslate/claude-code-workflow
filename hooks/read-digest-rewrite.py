#!/usr/bin/env python3
"""PreToolUse hook on Read: substitute a LOCAL-MODEL digest (outline + summary +
verbatim critical lines + head) for an unbounded Read of a large PROSE/LOG file.

Why (2026-09-17, client-app M3 forensics): in one controller session 61% of the bytes
entering context were Read results and 31% Bash results; the model's own text was
2%. Every byte is re-read at cache price on every later turn, so what ENTERS the
window is the cost. The existing read-guards cover images, media, dependency
type-defs, build artifacts and oversized source; they do not cover the reports,
review files, plans, logs and diffs a controller reads to orient itself — the
largest class. This hook digests those on evo (the Strix Halo box), the way
`ldigest` does for command output, using the SAME deny-with-substitute mechanism
as `read-image-rewrite` / `read-media-rewrite`.

Digest for orientation, verbatim for action: the substitute always carries an
OUTLINE with line numbers (markdown headings, `## `-style, or `=== ` log sections)
so the next Read can be an exact offset/limit slice. Critical lines (errors,
failures, verdict markers) survive verbatim; the model never gets to delete them.

Fires ONLY when: tool==Read, the path has a prose/log extension (.md .log .txt
.diff .patch .out .csv .rst — never source, never .json), size ≥
CLAUDE_DIGEST_MIN_BYTES (default 24 KB), NO offset/limit, and CLAUDE_RAW_DIGEST is
unset. Fail-open: any error, evo unreachable, or the model timing out → exit 0 and
the Read proceeds unchanged.

Escape: CLAUDE_RAW_DIGEST=1. Threshold: CLAUDE_DIGEST_MIN_BYTES. Model:
CLAUDE_DIGEST_MODEL (default qwen3:30b-a3b-instruct-2507-q8_0 — a fast MoE on evo).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lib"))
import hooklib  # noqa: E402

MIN_BYTES = int(os.environ.get("CLAUDE_DIGEST_MIN_BYTES") or 24 * 1024)
MODEL = os.environ.get("CLAUDE_DIGEST_MODEL") or "qwen3:30b-a3b-instruct-2507-q8_0"
TIMEOUT = int(os.environ.get("CLAUDE_DIGEST_TIMEOUT") or 75)
MAX_CHARS = 90_000             # ~28K tokens into the model; beyond that, the tail is outlined only
# Above this the model call needs num_ctx 65536 and blew the 75 s timeout 48
# times (37% of runs, audit A9 2026-11-02): pass the Read through untouched.
HARD_PASS_CHARS = int(os.environ.get("CLAUDE_DIGEST_HARD_PASS_CHARS") or 120_000)
EXT = (".md", ".log", ".txt", ".diff", ".patch", ".out", ".csv", ".rst")
EXCLUDE_DIRS = ("/node_modules/", "/.next/", "/dist/", "/.git/")
HEAD_LINES = 25
HEADING_RE = re.compile(r"^(#{1,4} .+|={3,} .+|-- .+ --|\[[A-Z][^\]]{2,40}\]|#+ .+)$")
CRITICAL_RE = re.compile(
    r"(\berror\b|fail(ed|ure)?|exception|traceback|panic|fatal|GATE_RC|MIGRATE_RC|"
    r"Verdict|Status:|APPROVED|APPROVE WITH|REJECT|NEEDS ANOTHER|BLOCK(ING|ED)|Important|"
    r"✗|✖|❌|\bFAIL\b|\bERR\b|\bSTOP\b)", re.IGNORECASE)

PROMPT = ("You are compressing a document for an engineer who will act on it. Write a "
          "faithful digest in 10-18 terse lines: what the document is, its verdicts and "
          "decisions, every concrete number, every file path or command a reader must go to, "
          "and every open item. Quote identifiers exactly; never invent; say 'not stated' "
          "rather than guess. Do not use markdown headings.\n\nDOCUMENT:\n")


def _candidate(path: str) -> bool:
    p = path.replace("\\", "/").lower()
    return p.endswith(EXT) and not any(x in p for x in EXCLUDE_DIRS)


def _outline(lines, cap=70):
    out = []
    for i, ln in enumerate(lines, 1):
        if HEADING_RE.match(ln.strip()) and len(ln) < 160:
            out.append(f"{i:>6}  {ln.strip()[:120]}")
            if len(out) >= cap:
                out.append(f"       … (+ more headings; total {len(lines)} lines)")
                break
    return out


def _critical(lines, cap=30):
    out = []
    for i, ln in enumerate(lines, 1):
        if CRITICAL_RE.search(ln) and len(ln.strip()) > 3:
            out.append(f"{i:>6}  {ln.rstrip()[:200]}")
            if len(out) >= cap:
                out.append("       … (+ more critical lines — Read a slice)")
                break
    return out


def _resolve_evo():
    try:
        import ollama_tier as ot
        return ot.resolve("evo")
    except Exception:
        return None


def _summarize(text: str) -> str:
    base = _resolve_evo()
    if not base:
        raise RuntimeError("evo tier unavailable")
    import ollama_tier as ot
    need = int(len(text) / 3.2) + 2048
    ctx = next((s for s in (8192, 16384, 32768, 65536) if s >= need), 65536)
    body = json.dumps({"model": MODEL, "prompt": PROMPT + text, "stream": False, "think": False,
                       "options": ot.gen_options(num_ctx=ctx, num_predict=700)}).encode()
    req = urllib.request.Request(f"{base}/api/generate", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read()).get("response", "").strip()


def _log(path: str, orig: int, new: int, ms: int, ok: bool) -> None:
    try:
        import usage_log
        usage_log.log_event("read-digest-rewrite", event="digest",
                            outcome="success" if ok else "error",
                            detail=f"{Path(path).name}:{orig}->{new}:{ms}ms", cwd=os.getcwd())
    except Exception:
        pass


def main() -> int:
    ev = hooklib.read_event()
    if ev is None:
        return 0
    try:
        if ev.tool_name != "Read" or os.environ.get("CLAUDE_RAW_DIGEST"):
            return 0
        fp = ev.file_path
        if not fp or not _candidate(fp) or ev.bounded:
            return 0
        path = Path(fp)
        if not path.is_file():
            return 0
        size = path.stat().st_size
        if size < MIN_BYTES:
            return 0
        text = path.read_text(encoding="utf-8", errors="replace")
        if len(text) > HARD_PASS_CHARS:
            sys.stderr.write(f"read-digest-rewrite: {path.name} is {len(text)//1024} KB "
                             f"(> {HARD_PASS_CHARS//1024} KB hard-pass) — read raw; use offset/limit\n")
            return 0
        lines = text.splitlines()
        t0 = time.monotonic()
        try:
            summary = _summarize(text[:MAX_CHARS])
            ok = bool(summary)
        except Exception as e:  # evo down / timeout → fail-open, read proceeds
            _log(fp, size, 0, int((time.monotonic() - t0) * 1000), False)
            sys.stderr.write(f"read-digest-rewrite: passthrough ({str(e)[:80]})\n")
            return 0
        if not ok:
            return 0
        parts = [f"[read-digest] {path.name} — {size // 1024} KB, {len(lines)} lines, digested on "
                 f"evo ({MODEL}). This is a DIGEST for orientation; for anything you will act on "
                 f"(a line number, a command, a finding), Read the exact slice with offset/limit "
                 f"using the OUTLINE below. Set CLAUDE_RAW_DIGEST=1 to read the file raw.",
                 "", "SUMMARY:", summary]
        ol = _outline(lines)
        if ol:
            parts += ["", "OUTLINE (line  heading):", *ol]
        cr = _critical(lines)
        if cr:
            parts += ["", "PRESERVED VERBATIM (verdict / error lines):", *cr]
        parts += ["", f"HEAD (first {HEAD_LINES} lines):", *lines[:HEAD_LINES]]
        if len(text) > MAX_CHARS:
            parts += ["", f"NOTE: only the first {MAX_CHARS} chars were summarized; the outline covers the whole file."]
        sub = "\n".join(parts)
        _log(fp, size, len(sub), int((time.monotonic() - t0) * 1000), True)
        hooklib.deny(sub, log_detail=f"read-digest-rewrite:{path.name}",
                     session_id=ev.session_id, cwd=ev.cwd)
        return 0
    except Exception:
        return 0


if __name__ == "__main__":
    sys.exit(main())
