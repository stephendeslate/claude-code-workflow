#!/usr/bin/env python3
"""
PreToolUse hook on WebSearch: route every WebSearch through a local
meta-search pipeline instead of Claude's built-in WebSearch.

Why:
  - Built-in WebSearch is opaque (we don't see source coverage; ranking
    is fixed). With local hardware (Strix Halo + Ollama) and a local
    SearXNG instance aggregating Google/Bing/DDG/etc., we can do
    strictly better: more results, transparent sourcing, local rerank,
    and optional cited synthesis.
  - Same substitution mechanism as webfetch-rewrite.py: deny + reason.

Backends:
  - SearXNG      primary; auto-detected at the tailnet FQDN below,
                 override with CLAUDE_SEARCH_SEARXNG=URL
  - Wikipedia    supplementary (full-text query API); always queried
  - Brave API    optional; CLAUDE_SEARCH_BRAVE_KEY=...

Pipeline:
  1. Query enabled backends in parallel.
  2. Dedupe by canonical URL (host + path).
  3. Rerank with local Ollama qwen3.5:2b (unless CLAUDE_SEARCH_NO_RERANK).
  4. Trim to N (default 10, override via CLAUDE_SEARCH_COUNT).
  5. If CLAUDE_SEARCH_SYNTHESIZE=1: fetch top-3 pages with `lfetch` (in parallel),
     summarize with qwen3.5:9b into a cited brief, prepend to result.

Env knobs:
  CLAUDE_SEARCH_BYPASS=1         pass through (use built-in WebSearch)
  CLAUDE_SEARCH_NO_RERANK=1      skip Ollama rerank (faster)
  CLAUDE_SEARCH_SYNTHESIZE=1     opt-in synthesis (slower, higher signal)
  CLAUDE_SEARCH_SEARXNG=URL      override SearXNG base URL
  CLAUDE_SEARCH_BRAVE_KEY=KEY    Brave Search API token
  CLAUDE_SEARCH_COUNT=N          max results returned (default 10)

Fail-open: any error → exit 0 with no decision; built-in WebSearch runs.
"""
from __future__ import annotations

import concurrent.futures
import html as htmllib
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

LFETCH_BIN = Path.home() / ".local" / "bin" / "lfetch"
OLLAMA_URL = "http://localhost:11434/api/generate"   # fallback only (evo-local)


def _ollama_url() -> str:
    """Rerank runs on the MAC tier (127.0.0.1:11500, verified by ltier); the old
    hardcoded localhost:11434 is not an Ollama on the Mac, so rerank failed
    open on every search (audit A8, 2026-11-02). Fail-open to the constant."""
    try:
        import sys as _sys
        _sys.path.insert(0, str(Path.home() / "dotfiles" / "lib"))
        import ollama_tier
        return ollama_tier.resolve("mac").rstrip("/") + "/api/generate"
    except Exception:
        return OLLAMA_URL
RERANK_MODEL = "qwen3.5:2b"
SYNTH_MODEL = "qwen3.5:9b"

# SearXNG runs in Docker on evo-x2, published ONLY on its Tailscale interface
# (BASE_URL=http://evo-x2:8888). Reach it by the MagicDNS *FQDN*, not "localhost"
# (the container isn't bound to loopback) and not the bare "evo-x2" hostname
# (on evo itself that resolves to 127.0.1.1 via /etc/hosts, which the container
# doesn't bind). The FQDN resolves to the tailnet IP from evo AND the Mac, and
# survives tailnet IP reassignment. Override per-machine with CLAUDE_SEARCH_SEARXNG.
DEFAULT_SEARXNG = "http://evo-x2.tail07f27c.ts.net:8888"
DEFAULT_COUNT = 10
LFETCH_TIMEOUT = 25
RERANK_TIMEOUT = 30
SYNTH_TIMEOUT = 90
SYNTH_FETCH_TIMEOUT = 20  # per page, all three in parallel
# One deadline for the whole hook (its settings.json timeout is 120 s): search + rerank + fetch +
# brief could otherwise add up past it. Synthesis runs on what is left, and is skipped below this.
HOOK_BUDGET = 112
SYNTH_MIN_SECONDS = 30
PARALLEL_TIMEOUT = 25
SEARXNG_PROBE_TIMEOUT = 0.5


@dataclass
class Result:
    title: str
    url: str
    snippet: str
    source: str


# ---------- hook protocol ----------

def _passthrough(reason: str = "") -> int:
    if reason:
        print(f"websearch-rewrite: {reason}", file=sys.stderr)
    return 0


def _deny(text: str) -> int:
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": text,
        }
    }
    sys.stdout.write(json.dumps(payload))
    return 0


# ---------- helpers ----------

_TAG_RE = re.compile(r"<[^>]+>")


def _strip_tags(s: str) -> str:
    return htmllib.unescape(_TAG_RE.sub("", s)).strip()


def _lfetch(url: str, *, strip: bool = False, js: bool = False,
            timeout: int = LFETCH_TIMEOUT) -> Optional[str]:
    if not (LFETCH_BIN.is_file() or LFETCH_BIN.is_symlink()):
        return None
    args = [str(LFETCH_BIN)]
    if js:
        args.append("--js")
    if strip:
        args.append("--strip")
    args.append(url)
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _searxng_url() -> Optional[str]:
    """Pick a SearXNG base URL: env override, else probe the default port."""
    explicit = os.environ.get("CLAUDE_SEARCH_SEARXNG", "").strip()
    if explicit:
        return explicit.rstrip("/")
    # Probe default
    try:
        parsed = urllib.parse.urlparse(DEFAULT_SEARXNG)
        host = parsed.hostname or "localhost"
        port = parsed.port or 80
        with socket.create_connection((host, port), timeout=SEARXNG_PROBE_TIMEOUT):
            return DEFAULT_SEARXNG.rstrip("/")
    except OSError:
        return None


# ---------- source: SearXNG ----------

def search_searxng(base: str, query: str, count: int) -> list[Result]:
    api = base + "/search?" + urllib.parse.urlencode({
        "q": query, "format": "json",
    })
    req = urllib.request.Request(api, headers={
        "User-Agent": "claude-websearch-rewrite/1",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"websearch-rewrite: searxng fetch failed: {e!r}", file=sys.stderr)
        return []
    out: list[Result] = []
    for r in (data.get("results") or [])[:count * 3]:
        url = r.get("url", "")
        if not url:
            continue
        engine = r.get("engine", "searxng")
        out.append(Result(
            title=_strip_tags(r.get("title", "")),
            url=url,
            snippet=_strip_tags(r.get("content", "")),
            source=f"searxng/{engine}",
        ))
    return out


# ---------- source: Wikipedia (supplementary, full-text query) ----------

def search_wikipedia(query: str, count: int = 5) -> list[Result]:
    api = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
        "action": "query", "list": "search", "srsearch": query,
        "srlimit": str(count), "format": "json",
    })
    body = _lfetch(api, timeout=12)
    if not body:
        return []
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return []
    out: list[Result] = []
    for r in (data.get("query") or {}).get("search", []):
        title = r.get("title", "")
        if not title:
            continue
        url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(
            title.replace(" ", "_"), safe=":/"
        )
        out.append(Result(
            title=title, url=url,
            snippet=_strip_tags(r.get("snippet", "")),
            source="wikipedia",
        ))
    return out


# ---------- source: Brave Search API (optional) ----------

def search_brave_api(query: str, count: int) -> list[Result]:
    key = os.environ.get("CLAUDE_SEARCH_BRAVE_KEY", "").strip()
    if not key:
        return []
    api = "https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode({
        "q": query, "count": str(min(count, 20)),
    })
    req = urllib.request.Request(api, headers={
        "Accept": "application/json",
        "X-Subscription-Token": key,
        "User-Agent": "claude-websearch-rewrite/1",
    })
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return []
    web = (data.get("web") or {}).get("results") or []
    return [
        Result(
            title=_strip_tags(r.get("title", "")),
            url=r.get("url", ""),
            snippet=_strip_tags(r.get("description", "")),
            source="brave-api",
        )
        for r in web if r.get("url")
    ]


# ---------- dedupe ----------

def _canonical(u: str) -> str:
    try:
        p = urllib.parse.urlparse(u)
        host = p.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        path = p.path.rstrip("/")
        return f"{host}{path}"
    except Exception:
        return u


def dedupe(results: list[Result]) -> list[Result]:
    seen: dict[str, Result] = {}
    order: list[str] = []
    for r in results:
        key = _canonical(r.url)
        if key in seen:
            if len(r.snippet) > len(seen[key].snippet):
                seen[key] = r
        else:
            seen[key] = r
            order.append(key)
    return [seen[k] for k in order]


# ---------- local Ollama ----------

def _ollama(model: str, prompt: str, *, timeout: int) -> Optional[str]:
    payload = json.dumps({
        "model": model, "prompt": prompt, "stream": False,
        "think": False,
        "options": {"temperature": 0.0, "num_ctx": 8192},
        "keep_alive": "24h",
    }).encode("utf-8")
    req = urllib.request.Request(_ollama_url(), data=payload, headers={
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"websearch-rewrite: ollama call failed: {e!r}", file=sys.stderr)
        return None
    return data.get("response", "")


def rerank(query: str, results: list[Result], top_n: int) -> list[Result]:
    if len(results) <= top_n:
        return results
    listing = "\n".join(
        f"[{i}] {r.title} — {r.snippet[:160]}"
        for i, r in enumerate(results)
    )
    prompt = (
        f"You are a search-result reranker. Given a query and a numbered "
        f"list of candidates, output ONLY a JSON array of the {top_n} "
        f"most relevant indices, most-relevant first. No explanation, "
        f"no markdown fences, no commentary.\n\n"
        f"Query: {query}\n\n"
        f"Candidates:\n{listing}\n\n"
        f"Output (JSON array of indices only):"
    )
    out = _ollama(RERANK_MODEL, prompt, timeout=RERANK_TIMEOUT)
    if not out:
        return results[:top_n]
    m = re.search(r"\[[^\]]*\]", out)
    if not m:
        return results[:top_n]
    try:
        idxs = json.loads(m.group(0))
    except Exception:
        return results[:top_n]
    seen: set[int] = set()
    ranked: list[Result] = []
    for i in idxs:
        if isinstance(i, int) and 0 <= i < len(results) and i not in seen:
            seen.add(i)
            ranked.append(results[i])
    for i, r in enumerate(results):
        if len(ranked) >= top_n:
            break
        if i not in seen:
            ranked.append(r)
    return ranked[:top_n]


def synthesize(query: str, top: list[Result], deadline: Optional[float] = None) -> Optional[str]:
    if deadline is None:
        deadline = time.monotonic() + SYNTH_FETCH_TIMEOUT + SYNTH_TIMEOUT
    left = deadline - time.monotonic()
    if left < SYNTH_MIN_SECONDS:
        print(f"websearch-rewrite: {left:.0f}s left of the hook budget; synthesis skipped", file=sys.stderr)
        return None
    fetch_timeout = max(1, int(min(SYNTH_FETCH_TIMEOUT, left / 3)))
    # lfetch's normal extraction, the 3 pages in parallel. Not --strip: a strip takes ~60 s a page
    # (bake-off v3) and could never finish inside this hook; the brief model filters boilerplate
    # itself (owner decision 2026-12-05).
    pages: list[tuple[Result, str]] = []
    picked = top[:3]
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(picked))) as ex:
        bodies = list(ex.map(lambda r: _lfetch(r.url, timeout=fetch_timeout), picked))
    for r, body in zip(picked, bodies):
        if body and body.strip() and "NO MAIN CONTENT FOUND" not in body:
            pages.append((r, body[:8000]))
    if not pages:
        return None
    sources_block = "\n\n".join(
        f"[Source {i+1}: {r.title} — {r.url}]\n{body}"
        for i, (r, body) in enumerate(pages)
    )
    prompt = (
        f"You are summarizing web search results. Write a concise, "
        f"factual brief (~200 words) that answers the query. Cite sources "
        f"inline as [1], [2], [3] keyed to the Source numbers. Do NOT "
        f"invent facts that aren't in the sources.\n\n"
        f"Query: {query}\n\n{sources_block}\n\nBrief:"
    )
    brief_timeout = int(min(SYNTH_TIMEOUT, deadline - time.monotonic()))
    if brief_timeout < 5:
        return None
    return _ollama(SYNTH_MODEL, prompt, timeout=brief_timeout)


# ---------- output ----------

def format_output(query: str, results: list[Result],
                  synthesis: Optional[str], sources_used: list[str],
                  reranked: bool) -> str:
    note_bits = [f"sources: {', '.join(sources_used)}"]
    if reranked:
        note_bits.append(f"reranked by {RERANK_MODEL}")
    if synthesis:
        note_bits.append(f"synthesized by {SYNTH_MODEL}")
    header = (
        f"[WebSearch intercepted by websearch-rewrite hook — "
        f"{'; '.join(note_bits)}. Query: {query!r}]"
    )
    lines = [header, ""]
    if synthesis and synthesis.strip():
        lines.append(f"## Synthesized brief ({SYNTH_MODEL})")
        lines.append(synthesis.strip())
        lines.append("")
    lines.append(f"## {len(results)} search results")
    for i, r in enumerate(results, 1):
        lines.append("")
        lines.append(f"{i}. {r.title}  [{r.source}]")
        lines.append(f"   URL: {r.url}")
        if r.snippet:
            lines.append(f"   {r.snippet}")
    return "\n".join(lines)


# ---------- main ----------

def main() -> int:
    started = time.monotonic()
    raw = sys.stdin.read()
    try:
        env = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return _passthrough()

    if env.get("tool_name") != "WebSearch":
        return _passthrough()

    if os.environ.get("CLAUDE_SEARCH_BYPASS"):
        return _passthrough()

    tool_input = env.get("tool_input") or {}
    query = (tool_input.get("query") or "").strip()
    if not query:
        return _passthrough()

    try:
        count = max(1, min(int(os.environ.get("CLAUDE_SEARCH_COUNT", DEFAULT_COUNT)), 25))
    except ValueError:
        count = DEFAULT_COUNT

    searxng_base = _searxng_url()
    have_brave = bool(os.environ.get("CLAUDE_SEARCH_BRAVE_KEY"))
    if not searxng_base and not have_brave:
        return _passthrough(
            f"no SearXNG at {DEFAULT_SEARXNG} and no CLAUDE_SEARCH_BRAVE_KEY — "
            "falling back to built-in WebSearch"
        )

    sources_used: list[str] = []
    aggregated: list[Result] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs: dict = {ex.submit(search_wikipedia, query, 5): "wikipedia"}
        if searxng_base:
            futs[ex.submit(search_searxng, searxng_base, query, count)] = "searxng"
        if have_brave:
            futs[ex.submit(search_brave_api, query, count)] = "brave-api"

        done, _pending = concurrent.futures.wait(
            futs, timeout=PARALLEL_TIMEOUT,
            return_when=concurrent.futures.ALL_COMPLETED,
        )

        for fut in done:
            name = futs[fut]
            try:
                got = fut.result()
            except Exception as e:
                print(f"websearch-rewrite: {name} failed: {e!r}", file=sys.stderr)
                got = []
            if got:
                aggregated.extend(got)
                sources_used.append(f"{name}({len(got)})")

    if not aggregated:
        return _passthrough("all sources empty — falling back to built-in WebSearch")

    aggregated = dedupe(aggregated)

    # Fail open to built-in WebSearch when SearXNG is REACHABLE but DEGRADED:
    # its free engines (google/ddg/startpage/qwant) get rate-limited/captcha'd,
    # leaving only a single weak engine (e.g. bing) returning junk. The meta-search
    # advantage is gone when <2 engines answer, so built-in WebSearch is >= as good.
    # (Previously only the zero-results / unreachable case failed open.) Skipped when
    # a Brave key is set, since Brave is a reliable backstop engine.
    if searxng_base and not have_brave:
        _engines = {r.source for r in aggregated if r.source.startswith("searxng/")}
        if len(_engines) < 2:
            return _passthrough(
                "SearXNG degraded — only "
                f"{sorted(_engines) or ['no']} engine(s) answered "
                "(free engines rate-limited/captcha) — falling back to built-in WebSearch"
            )

    reranked = False
    if not os.environ.get("CLAUDE_SEARCH_NO_RERANK") and len(aggregated) > count:
        aggregated = rerank(query, aggregated, top_n=count)
        reranked = True
    else:
        aggregated = aggregated[:count]

    synthesis = None
    if os.environ.get("CLAUDE_SEARCH_SYNTHESIZE"):
        synthesis = synthesize(query, aggregated, deadline=started + HOOK_BUDGET)

    return _deny(format_output(query, aggregated, synthesis, sources_used, reranked))


if __name__ == "__main__":
    sys.exit(main())
