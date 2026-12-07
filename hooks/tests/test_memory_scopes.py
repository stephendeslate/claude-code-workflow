#!/usr/bin/env python3
"""Tests for Persistent Memory v2 (Phase 2 scopes): remote normalization,
scope resolution/ordering, and cross-scope dedup precedence."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("memory_lib", str(HOOKS_DIR / "memory_lib.py"))
ml = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ml)


def fake_embed(texts):
    # bag-of-words over a tiny vocab; deterministic, offline
    vocab = ["alpha", "beta", "gamma", "delta"]
    return [[1.0 if w in t.lower() else 0.0 for w in vocab] for t in texts]


def _fact(mem: Path, name: str, body: str, ftype: str = "project"):
    (mem / f"{name}.md").write_text(
        f"---\nname: {name}\ndescription: {body[:40]}\n"
        f"metadata:\n  type: {ftype}\n---\n{body}\n")


class TestRemoteNormalization(unittest.TestCase):
    def test_forms_collapse_to_same_id(self):
        forms = [
            "git@github.com:sjd-labs/client-app.git",
            "https://github.com/sjd-labs/client-app.git",
            "https://github.com/sjd-labs/client-app",
            "ssh://git@github.com/sjd-labs/client-app.git",
        ]
        ids = {ml.normalize_remote(f) for f in forms}
        self.assertEqual(len(ids), 1, f"forms must collapse: {ids}")
        self.assertEqual(ids.pop(), "github-com-sjd-labs-client-app")

    def test_port_bearing_forms_collapse(self):
        ids = {
            ml.normalize_remote("ssh://git@github.com:22/sjd-labs/client-app.git"),
            ml.normalize_remote("git@github.com:sjd-labs/client-app.git"),
            ml.normalize_remote("https://github.com:443/sjd-labs/client-app"),
        }
        self.assertEqual(ids, {"github-com-sjd-labs-client-app"})

    def test_distinct_repos_distinct_ids(self):
        a = ml.normalize_remote("git@github.com:sjd-labs/client-app.git")
        b = ml.normalize_remote("git@github.com:sjd-labs/pocketplur.git")
        self.assertNotEqual(a, b)

    def test_bad_input(self):
        self.assertIsNone(ml.normalize_remote(""))
        self.assertIsNone(ml.normalize_remote("not a url"))

    def test_slugify(self):
        self.assertEqual(ml._slugify("Foo/Bar_Baz.qux"), "foo-bar-baz-qux")


class TestScopeResolution(unittest.TestCase):
    def test_order_global_first_legacy_last(self):
        orig = ml.canonical_repo_id
        ml.canonical_repo_id = lambda cwd: "github-com-sjd-labs-client-app"
        try:
            scopes = ml.resolve_scopes(Path("/Users/x/Developer/client-app"))
        finally:
            ml.canonical_repo_id = orig
        labels = [s["label"] for s in scopes]
        self.assertEqual(labels[0], "global")
        self.assertTrue(labels[1].startswith("project:"))
        self.assertEqual(labels[-1], "legacy")

    def test_no_remote_skips_project_scope(self):
        orig = ml.canonical_repo_id
        ml.canonical_repo_id = lambda cwd: None
        try:
            scopes = ml.resolve_scopes(Path("/tmp/not-a-repo"))
        finally:
            ml.canonical_repo_id = orig
        labels = [s["label"] for s in scopes]
        self.assertEqual(labels, ["global", "legacy"])

    def test_canonical_repo_id_never_raises_offmrepo(self):
        # A non-repo path must yield None, not raise (fail-open on recall path).
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(ml.canonical_repo_id(Path(d)))

    def test_write_targets(self):
        orig = ml.canonical_repo_id
        ml.canonical_repo_id = lambda cwd: "github-com-sjd-labs-pocketplur"
        try:
            t = ml.write_targets(Path("/Users/x/Developer/pocketplur"))
        finally:
            ml.canonical_repo_id = orig
        self.assertEqual(t["canonical_id"], "github-com-sjd-labs-pocketplur")
        self.assertTrue(str(t["project"]).endswith(
            "_repo-github-com-sjd-labs-pocketplur/memory"))


class TestCrossScopeDedup(unittest.TestCase):
    def _patch_scopes(self, gdir, ldir):
        self._orig = ml.resolve_scopes
        ml.resolve_scopes = lambda cwd: [
            {"dir": gdir, "label": "global"},
            {"dir": ldir, "label": "legacy"},
        ]

    def tearDown(self):
        if hasattr(self, "_orig"):
            ml.resolve_scopes = self._orig

    def test_first_scope_wins_on_name_collision(self):
        with tempfile.TemporaryDirectory() as d:
            g = Path(d) / "global"; g.mkdir()
            le = Path(d) / "legacy"; le.mkdir()
            _fact(g, "shared", "alpha global version", "feedback")
            _fact(le, "shared", "beta legacy version", "feedback")
            _fact(le, "only-legacy", "gamma", "project")
            self._patch_scopes(g, le)
            facts = ml.list_facts_merged(Path("/x"))
            by = {f["name"]: f for f in facts}
            self.assertEqual(len(facts), 2)  # 'shared' deduped
            self.assertEqual(by["shared"]["scope"], "global")
            self.assertIn("global version", by["shared"]["body"])
            self.assertEqual(by["only-legacy"]["scope"], "legacy")

    def test_recall_corpus_dedup_and_embed(self):
        orig_embed = ml.embed
        ml.embed = fake_embed
        try:
            with tempfile.TemporaryDirectory() as d:
                g = Path(d) / "global"; g.mkdir()
                le = Path(d) / "legacy"; le.mkdir()
                _fact(g, "shared", "alpha", "feedback")
                _fact(le, "shared", "beta", "feedback")
                _fact(le, "extra", "delta", "project")
                self._patch_scopes(g, le)
                facts, nv = ml.recall_corpus(Path("/x"))
                names = {f["name"] for f in facts}
                self.assertEqual(names, {"shared", "extra"})
                self.assertEqual(set(nv), {"shared", "extra"})
                # 'shared' vector came from the GLOBAL copy (alpha), not legacy (beta)
                self.assertEqual(nv["shared"], fake_embed(
                    [ml.DOC_PREFIX + "shared\nalpha\nalpha"])[0])
        finally:
            ml.embed = orig_embed


if __name__ == "__main__":
    unittest.main()
