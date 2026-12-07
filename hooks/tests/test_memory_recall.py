#!/usr/bin/env python3
"""RED→GREEN tests for Persistent Memory v1 (Tier 1a/1b recall).

Covers memory_lib pure functions, the embedding cache (batched + content-hash
invalidation, with the network embedder monkeypatched), semantic ranking, the
memory-recall UserPromptSubmit hook's build_recall, and its fail-open contract.
No network: ml.embed is replaced with a deterministic bag-of-words embedder.
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent

spec = importlib.util.spec_from_file_location("memory_lib", str(HOOKS_DIR / "memory_lib.py"))
ml = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ml)
# Register so memory-recall.py's `import memory_lib` binds to THIS instance —
# otherwise the hook loads a second copy and our monkeypatches (and offline
# guarantee) silently don't apply. mr.ml is then the same object as ml.
sys.modules["memory_lib"] = ml

mr_spec = importlib.util.spec_from_file_location("memory_recall", str(HOOKS_DIR / "memory-recall.py"))
mr = importlib.util.module_from_spec(mr_spec)
mr_spec.loader.exec_module(mr)
assert mr.ml is ml, "hook must share the patched memory_lib instance"

# --- deterministic offline embedder -----------------------------------------
VOCAB = ["booking", "hold", "expired", "stripe", "webhook",
         "festival", "theme", "color", "mobile", "parity"]


def fake_embed(texts):
    out = []
    for t in texts:
        tl = t.lower()
        out.append([1.0 if w in tl else 0.0 for w in VOCAB])
    return out


def fake_embed_fail(texts):
    return None  # simulate evo unreachable


FACT_BOOKING = """---
name: booking-hold-ttl
description: Booking holds expire after a Stripe webhook timeout
metadata:
  type: project
---
A booking hold in the KV store expires when the Stripe webhook is late.
"""

FACT_THEME = """---
name: festival-theming
description: Per-festival theme color tokens
metadata:
  type: reference
---
Each festival has its own theme color tokens for light and dark mode.
"""

MEMORY_INDEX = """- [Booking hold TTL](booking-hold-ttl.md) — holds expire on webhook timeout
- [Festival theming](festival-theming.md) — per-festival color tokens
"""


def _make_store(tmp: Path) -> Path:
    mem = tmp / "memory"
    mem.mkdir(parents=True)
    (mem / "booking-hold-ttl.md").write_text(FACT_BOOKING)
    (mem / "festival-theming.md").write_text(FACT_THEME)
    (mem / "MEMORY.md").write_text(MEMORY_INDEX)
    return mem


class TestPureFunctions(unittest.TestCase):
    def test_parse_frontmatter(self):
        fm = ml.parse_frontmatter(FACT_BOOKING)
        self.assertEqual(fm["name"], "booking-hold-ttl")
        self.assertIn("expire", fm["description"])
        self.assertEqual(fm["type"], "project")

    def test_cosine_orthogonal_and_identical(self):
        self.assertAlmostEqual(ml.cosine([1, 0], [0, 1]), 0.0)
        self.assertAlmostEqual(ml.cosine([1, 1], [1, 1]), 1.0)
        self.assertEqual(ml.cosine([], [1]), 0.0)  # guard

    def test_list_facts_excludes_index(self):
        with tempfile.TemporaryDirectory() as d:
            mem = _make_store(Path(d))
            facts = ml.list_facts(mem)
            names = {f["name"] for f in facts}
            self.assertEqual(names, {"booking-hold-ttl", "festival-theming"})
            self.assertTrue(all("MEMORY.md" != f["filename"] for f in facts))

    def test_read_index(self):
        with tempfile.TemporaryDirectory() as d:
            mem = _make_store(Path(d))
            self.assertIn("Festival theming", ml.read_index(mem))

    def test_missing_store_is_empty_not_error(self):
        self.assertEqual(ml.list_facts(Path("/no/such/dir")), [])
        self.assertIsNone(ml.read_index(Path("/no/such/dir")))


class TestEmbeddingCache(unittest.TestCase):
    def test_batched_then_cached(self):
        calls = {"n": 0}

        def counting(texts):
            calls["n"] += 1
            return fake_embed(texts)

        orig = ml.embed
        ml.embed = counting
        try:
            with tempfile.TemporaryDirectory() as d:
                mem = _make_store(Path(d))
                facts = ml.list_facts(mem)
                v1 = ml.embed_facts(mem, facts)
                self.assertEqual(set(v1), {"booking-hold-ttl", "festival-theming"})
                self.assertEqual(calls["n"], 1, "first run = one batched embed call")
                self.assertTrue((mem / ".embeddings.json").is_file())
                # Second run: all cache hits, no embed call.
                ml.embed_facts(mem, facts)
                self.assertEqual(calls["n"], 1, "cache hit → no new embed call")
        finally:
            ml.embed = orig

    def test_content_change_invalidates(self):
        calls = {"n": 0}

        def counting(texts):
            calls["n"] += 1
            return fake_embed(texts)

        orig = ml.embed
        ml.embed = counting
        try:
            with tempfile.TemporaryDirectory() as d:
                mem = _make_store(Path(d))
                facts = ml.list_facts(mem)
                ml.embed_facts(mem, facts)
                self.assertEqual(calls["n"], 1)
                # Mutate one fact → only that one re-embeds.
                (mem / "booking-hold-ttl.md").write_text(
                    FACT_BOOKING + "\nNow with a stripe webhook retry note.\n")
                facts2 = ml.list_facts(mem)
                ml.embed_facts(mem, facts2)
                self.assertEqual(calls["n"], 2, "changed fact triggers a re-embed")
        finally:
            ml.embed = orig

    def test_embed_unavailable_returns_cached_only(self):
        orig = ml.embed
        ml.embed = fake_embed_fail
        try:
            with tempfile.TemporaryDirectory() as d:
                mem = _make_store(Path(d))
                facts = ml.list_facts(mem)
                # No cache yet + embed fails → empty, not error.
                self.assertEqual(ml.embed_facts(mem, facts), {})
        finally:
            ml.embed = orig

    def test_cache_drops_deleted_fact(self):
        orig = ml.embed
        ml.embed = fake_embed
        try:
            with tempfile.TemporaryDirectory() as d:
                mem = _make_store(Path(d))
                ml.embed_facts(mem, ml.list_facts(mem))
                (mem / "festival-theming.md").unlink()
                ml.embed_facts(mem, ml.list_facts(mem))
                cache = json.loads((mem / ".embeddings.json").read_text())
                self.assertNotIn("festival-theming", cache["facts"])
                self.assertIn("booking-hold-ttl", cache["facts"])
        finally:
            ml.embed = orig

    def test_mixed_hit_and_miss_preserves_vector_alignment(self):
        """A cache hit + a fresh fact in one call: the fresh fact must get
        ITS OWN vector, not a misaligned one from the zip(stale, vecs)."""
        orig = ml.embed
        ml.embed = fake_embed
        try:
            with tempfile.TemporaryDirectory() as d:
                mem = _make_store(Path(d))
                ml.embed_facts(mem, ml.list_facts(mem))  # warm cache for 2 facts
                # Add a third, distinctive fact; booking+festival stay cached.
                (mem / "mobile-parity.md").write_text(
                    "---\nname: mobile-parity\ndescription: mobile parity\n---\n"
                    "Mobile parity ships in the same PR.\n")
                facts = ml.list_facts(mem)
                vecs = ml.embed_facts(mem, facts)
                expected = fake_embed([ml.DOC_PREFIX + ml.embed_text_for_fact(
                    next(f for f in facts if f["name"] == "mobile-parity"))])[0]
                self.assertEqual(vecs["mobile-parity"], expected)
                # And the cached ones are unchanged / present.
                self.assertIn("booking-hold-ttl", vecs)
        finally:
            ml.embed = orig

    def test_corrupt_cache_recovers(self):
        orig = ml.embed
        ml.embed = fake_embed
        try:
            with tempfile.TemporaryDirectory() as d:
                mem = _make_store(Path(d))
                (mem / ".embeddings.json").write_text("{not valid json")
                vecs = ml.embed_facts(mem, ml.list_facts(mem))  # must not raise
                self.assertEqual(set(vecs), {"booking-hold-ttl", "festival-theming"})
        finally:
            ml.embed = orig

    def test_empty_query_makes_no_network_call(self):
        calls = {"n": 0}

        def counting(texts):
            calls["n"] += 1
            return fake_embed(texts)

        orig = ml.embed
        ml.embed = counting
        try:
            self.assertIsNone(ml.embed_query("   "))
            self.assertEqual(calls["n"], 0, "empty query must not embed")
        finally:
            ml.embed = orig


class TestRecallHook(unittest.TestCase):
    def setUp(self):
        self._orig_embed = ml.embed
        self._orig_dir = ml.memory_dir_for_cwd
        # isolate the once-per-session marker from the live ~/.claude store
        self._seen = tempfile.TemporaryDirectory()
        os.environ["MEMORY_RECALL_SEEN_DIR"] = self._seen.name

    def tearDown(self):
        ml.embed = self._orig_embed
        ml.memory_dir_for_cwd = self._orig_dir
        os.environ.pop("MEMORY_RECALL_SEEN_DIR", None)
        self._seen.cleanup()

    def test_relevant_fact_recalled_irrelevant_filtered(self):
        ml.embed = fake_embed
        with tempfile.TemporaryDirectory() as d:
            mem = _make_store(Path(d))
            ml.memory_dir_for_cwd = lambda cwd: mem
            ctx = mr.build_recall(
                "why did the booking hold expire after the stripe webhook?", Path(d))
            self.assertIsNotNone(ctx)
            self.assertIn("booking-hold-ttl", ctx)
            self.assertNotIn("festival-theming", ctx)  # 0 overlap, below floor

    def test_fail_open_when_embed_unavailable(self):
        ml.embed = fake_embed_fail
        with tempfile.TemporaryDirectory() as d:
            mem = _make_store(Path(d))
            ml.memory_dir_for_cwd = lambda cwd: mem
            ctx = mr.build_recall("anything about bookings", Path(d))
            self.assertIsNone(ctx, "embed down → no recall, fail open")

    def test_empty_store_no_recall(self):
        ml.embed = fake_embed
        with tempfile.TemporaryDirectory() as d:
            empty = Path(d) / "memory"
            empty.mkdir()
            # Isolate ALL scopes to the empty dir — resolve_scopes always also
            # includes the real _global scope, so patching memory_dir_for_cwd
            # alone leaves _global's live facts loadable (machine-dependent on
            # whether the embedder is up). Patch resolve_scopes for a truly
            # empty store, independent of host/_global state.
            orig = ml.resolve_scopes
            ml.resolve_scopes = lambda cwd: [{"dir": empty, "label": "legacy"}]
            try:
                self.assertIsNone(mr.build_recall("bookings and holds", Path(d)))
            finally:
                ml.resolve_scopes = orig

    def test_should_skip_trivial_and_slash(self):
        self.assertTrue(mr._should_skip("ok"))
        self.assertTrue(mr._should_skip("/clear"))
        self.assertTrue(mr._should_skip("!ls"))
        self.assertFalse(mr._should_skip("why did the booking hold expire?"))

    def test_main_emits_valid_hook_json(self):
        # Smoke: main() over stdin with a relevant prompt emits parseable JSON.
        orig = ml.embed
        ml.embed = fake_embed
        try:
            with tempfile.TemporaryDirectory() as d:
                mem = _make_store(Path(d))
                mr.ml.memory_dir_for_cwd = lambda cwd: mem
                import io
                import sys
                stdin = io.StringIO(json.dumps(
                    {"prompt": "booking hold expired via stripe webhook",
                     "cwd": d, "session_id": "test"}))
                out = io.StringIO()
                old_in, old_out = sys.stdin, sys.stdout
                sys.stdin, sys.stdout = stdin, out
                try:
                    rc = mr.main()
                finally:
                    sys.stdin, sys.stdout = old_in, old_out
                self.assertEqual(rc, 0)
                payload = json.loads(out.getvalue())
                self.assertEqual(
                    payload["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
                self.assertIn("booking-hold-ttl",
                              payload["hookSpecificOutput"]["additionalContext"])
        finally:
            ml.embed = orig


if __name__ == "__main__":
    unittest.main()


class TestRecallOncePerSession(unittest.TestCase):
    """Audit A2 (2026-11-02): one session received 2,230 injections of 380 unique
    facts (~2.08M tokens). A fact is injected once per session; /compact resets."""

    def setUp(self):
        self._orig_embed = ml.embed
        self._orig_scopes = ml.resolve_scopes
        self._tmp = tempfile.TemporaryDirectory()
        self.seen_dir = Path(self._tmp.name) / "seen"
        os.environ["MEMORY_RECALL_SEEN_DIR"] = str(self.seen_dir)
        mem = _make_store(Path(self._tmp.name))
        ml.resolve_scopes = lambda cwd: [{"dir": mem, "label": "legacy"}]
        ml.embed = fake_embed
        self.cwd = Path(self._tmp.name)

    def tearDown(self):
        ml.embed = self._orig_embed
        ml.resolve_scopes = self._orig_scopes
        os.environ.pop("MEMORY_RECALL_SEEN_DIR", None)
        self._tmp.cleanup()

    def test_second_prompt_does_not_reinject(self):
        q = "why did the booking hold expire after the stripe webhook?"
        first = mr.build_recall(q, self.cwd, session_id="s1")
        self.assertIsNotNone(first)
        self.assertIn("booking-hold-ttl", first)
        second = mr.build_recall(q, self.cwd, session_id="s1")
        self.assertTrue(second is None or "booking-hold-ttl" not in second)

    def test_other_session_still_gets_the_fact(self):
        q = "why did the booking hold expire after the stripe webhook?"
        mr.build_recall(q, self.cwd, session_id="s1")
        other = mr.build_recall(q, self.cwd, session_id="s2")
        self.assertIsNotNone(other)
        self.assertIn("booking-hold-ttl", other)

    def test_marker_reset_on_compact(self):
        sys.path.insert(0, str(HOOKS_DIR))
        pcr_spec = importlib.util.spec_from_file_location(
            "postcompact_restore", str(HOOKS_DIR / "postcompact-restore.py"))
        pcr = importlib.util.module_from_spec(pcr_spec)
        pcr_spec.loader.exec_module(pcr)
        mr.mark_seen("s1", {"a", "b"})
        self.assertEqual(mr.load_seen("s1"), {"a", "b"})
        pcr.clear_recall_marker("s1")
        self.assertEqual(mr.load_seen("s1"), set())

    def test_no_session_id_means_no_dedupe(self):
        q = "why did the booking hold expire after the stripe webhook?"
        a = mr.build_recall(q, self.cwd)
        b = mr.build_recall(q, self.cwd)
        self.assertIn("booking-hold-ttl", a)
        self.assertIn("booking-hold-ttl", b)


class TestSeenMarkerRetention(unittest.TestCase):
    """Review 2026-11-02: ~/.claude/.memory-recall-seen/ gained a file per session
    and nothing removed them. mark_seen prunes markers older than 7 days."""

    def test_old_markers_pruned_on_mark(self):
        import time as _t
        with tempfile.TemporaryDirectory() as d:
            os.environ["MEMORY_RECALL_SEEN_DIR"] = d
            try:
                old = Path(d) / "old-session.json"; old.write_text("[]")
                stale = _t.time() - 10 * 86400
                os.utime(old, (stale, stale))
                mr.mark_seen("live", {"a"})
                self.assertFalse(old.exists())
                self.assertTrue((Path(d) / "live.json").exists())
            finally:
                os.environ.pop("MEMORY_RECALL_SEEN_DIR", None)
