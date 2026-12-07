"""Strip-caller budgets (owner decision 2026-12-05, after bake-off v3).

gemma4:e4b strips a long page in p50 59 s / p90 104 s / max 116 s (24 calls,
bakeoff/results/2026-12-05-small-jobs.json). WebFetch with --strip gets 125 s and
its hook a little more; search synthesis drops --strip (it could never finish
inside the 120 s hook) and fetches its pages in parallel."""
import importlib.machinery
import importlib.util
import json
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load(name, rel):
    ld = importlib.machinery.SourceFileLoader(name, str(ROOT / rel))
    spec = importlib.util.spec_from_loader(name, ld)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m  # dataclasses needs the module registered at exec time
    ld.exec_module(m)
    return m


def hook_timeout(script):
    s = json.loads((ROOT / "settings.json").read_text())
    for groups in s["hooks"].values():
        for g in groups:
            for h in g["hooks"]:
                if script in h.get("command", ""):
                    return h["timeout"]
    raise AssertionError(f"{script} not wired in settings.json")


class TestWebFetchStripBudget(unittest.TestCase):
    def setUp(self):
        self.wf = load("wf_strip", "hooks/webfetch-rewrite.py")

    def test_strip_gets_the_measured_max_and_plain_fetch_stays_60(self):
        self.assertEqual(self.wf.lfetch_timeout(strip=False), 60)
        self.assertGreaterEqual(self.wf.lfetch_timeout(strip=True), 116)

    def test_the_hook_outlives_its_own_lfetch(self):
        self.assertGreater(hook_timeout("webfetch-rewrite.py"), self.wf.lfetch_timeout(strip=True))


class TestSynthesisFetch(unittest.TestCase):
    def setUp(self):
        self.ws = load("ws_strip", "hooks/websearch-rewrite.py")

    def test_synthesis_fetches_without_strip_and_in_parallel(self):
        calls, live, peak = [], [0], [0]
        lock = threading.Lock()

        def fake(url, *, strip=False, js=False, timeout=0):
            with lock:
                calls.append(strip); live[0] += 1; peak[0] = max(peak[0], live[0])
            time.sleep(0.2)
            with lock:
                live[0] -= 1
            return "page body " + url

        self.ws._lfetch = fake
        self.ws._ollama = lambda *a, **k: "brief"
        top = [self.ws.Result(title=f"t{i}", url=f"https://e/{i}", snippet="", source="x") for i in range(3)]
        self.assertEqual(self.ws.synthesize("q", top), "brief")
        self.assertEqual(calls, [False, False, False])
        self.assertEqual(peak[0], 3)

    # review 2026-12-05: search (25 s) + rerank (30 s) + fetch (20 s) + brief (90 s) can pass the
    # 120 s hook, so synthesis runs on whatever is left of one deadline, or not at all.
    def test_the_budget_sits_inside_the_hook(self):
        self.assertLess(self.ws.HOOK_BUDGET, hook_timeout("websearch-rewrite.py"))

    def _run(self, left):
        got = {"fetch": [], "brief": []}
        self.ws._lfetch = lambda url, *, strip=False, js=False, timeout=0: got["fetch"].append(timeout) or "body"
        self.ws._ollama = lambda model, prompt, *, timeout: got["brief"].append(timeout) or "brief"
        top = [self.ws.Result(title="t", url=f"https://e/{i}", snippet="", source="x") for i in range(3)]
        out = self.ws.synthesize("q", top, deadline=time.monotonic() + left)
        return out, got

    def test_too_little_time_left_skips_synthesis_without_fetching(self):
        out, got = self._run(self.ws.SYNTH_MIN_SECONDS - 1)
        self.assertIsNone(out)
        self.assertEqual(got, {"fetch": [], "brief": []})

    def test_fetch_and_brief_never_outrun_the_deadline(self):
        out, got = self._run(50)
        self.assertEqual(out, "brief")
        self.assertTrue(all(t <= 50 for t in got["fetch"]), got)
        self.assertEqual(len(got["brief"]), 1)
        self.assertLessEqual(got["brief"][0], 50)


if __name__ == "__main__":
    unittest.main()
