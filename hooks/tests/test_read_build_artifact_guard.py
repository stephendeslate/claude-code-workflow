"""Tests for read-build-artifact-guard: deny big reads of generated build output
(.next chunks, ios/build), never touch source, honour offset/limit + escape hatch,
fail open.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "hooks" / "read-build-artifact-guard.py"


def run_hook(payload: dict, env_extra=None):
    env = dict(os.environ)
    env.pop("CLAUDE_RAW_BUILD", None)
    if env_extra:
        env.update(env_extra)
    p = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload),
                       capture_output=True, text=True, env=env)
    return p.stdout.strip()


def is_deny(out: str) -> bool:
    if not out:
        return False
    try:
        d = json.loads(out)
    except ValueError:
        return False
    return d.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


class BuildArtifactGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make(self, relpath: str, kb: int) -> Path:
        p = self.tmp / relpath
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x" * (kb * 1024), encoding="utf-8")
        return p

    def _read(self, path, **kw):
        ti = {"file_path": str(path)}
        ti.update(kw)
        return {"tool_name": "Read", "tool_input": ti}

    def test_big_next_chunk_denied(self):
        f = self._make("apps/web/.next/server/chunks/big._.js", 400)
        self.assertTrue(is_deny(run_hook(self._read(f))))

    def test_ios_build_manifest_denied(self):
        f = self._make("apps/mobile/ios/build/Build/manifest.json", 300)
        self.assertTrue(is_deny(run_hook(self._read(f))))

    def test_source_file_passes(self):
        f = self._make("apps/web/src/lib/big-source.ts", 400)
        self.assertEqual(run_hook(self._read(f)), "")

    def test_offset_passes_through(self):
        f = self._make("apps/web/.next/server/chunks/big._.js", 400)
        self.assertEqual(run_hook(self._read(f, offset=1, limit=50)), "")

    def test_small_artifact_passes(self):
        f = self._make("apps/web/.next/BUILD_ID", 1)  # < 50KB floor
        self.assertEqual(run_hook(self._read(f)), "")

    def test_escape_hatch_passes(self):
        f = self._make("apps/web/.next/server/chunks/big._.js", 400)
        self.assertEqual(run_hook(self._read(f), env_extra={"CLAUDE_RAW_BUILD": "1"}), "")

    def test_non_read_tool_passes(self):
        f = self._make("apps/web/.next/server/chunks/big._.js", 400)
        self.assertEqual(run_hook({"tool_name": "Edit",
                                   "tool_input": {"file_path": str(f)}}), "")

    def test_malformed_input_fails_open(self):
        p = subprocess.run([sys.executable, str(HOOK)], input="not json",
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
