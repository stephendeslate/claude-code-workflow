"""Audit A8 (2026-11-02): the rerank call hardcoded localhost:11434 — on the Mac
the local tier is 127.0.0.1:11500, so rerank failed open on every search."""
import importlib.machinery
import importlib.util
import sys
import types
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "websearch-rewrite.py"


def load():
    loader = importlib.machinery.SourceFileLoader("wsr", str(HOOK))
    spec = importlib.util.spec_from_loader("wsr", loader)
    m = importlib.util.module_from_spec(spec)
    sys.modules["wsr"] = m  # dataclasses needs the module registered at exec time
    loader.exec_module(m)
    return m


class TestRerankUrl(unittest.TestCase):
    def test_rerank_url_uses_mac_tier(self):
        fake = types.ModuleType("ollama_tier")
        fake.resolve = lambda tier: "http://127.0.0.1:11500"
        sys.modules["ollama_tier"] = fake
        try:
            m = load()
            self.assertEqual(m._ollama_url(), "http://127.0.0.1:11500/api/generate")
        finally:
            del sys.modules["ollama_tier"]

    def test_rerank_url_falls_back_when_tier_unavailable(self):
        fake = types.ModuleType("ollama_tier")
        def boom(tier):
            raise RuntimeError("down")
        fake.resolve = boom
        sys.modules["ollama_tier"] = fake
        try:
            m = load()
            self.assertTrue(m._ollama_url().endswith("/api/generate"))
        finally:
            del sys.modules["ollama_tier"]
