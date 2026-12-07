"""Audit A7 (2026-11-02): settings.json timeouts must cover what the hook does."""
import json
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _hooks(event):
    d = json.loads((REPO / "settings.json").read_text())
    return [h for e in d["hooks"][event] for h in e["hooks"]]


class TestSettingsWiring(unittest.TestCase):
    def test_task_lock_timeout_covers_ssh(self):
        h = next(h for h in _hooks("PreToolUse") if "enforce-task-registration" in h["command"])
        # the hook does ssh ConnectTimeout=3 + subprocess timeout 6 on dotfiles edits
        self.assertGreaterEqual(h["timeout"], 8)

    def test_asc_trigger_is_async_rewake(self):
        h = next(h for h in _hooks("PostToolUse") if "asc-build-health" in h["command"])
        self.assertTrue(h.get("asyncRewake") or h.get("async"))
