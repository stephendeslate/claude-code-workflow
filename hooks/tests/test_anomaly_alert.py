"""Audit A3 (2026-11-02): image Reads are billed by pixels (~1.5k tokens per
downscaled screenshot), not by the ~650 KB base64 the PostToolUse payload
carries. anomaly-alert must not log them as 100 KB+ anomalies."""
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("anomaly_alert", str(HOOKS_DIR / "anomaly-alert.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestAnomalyAlertImages(unittest.TestCase):
    def _run(self, mod, event):
        import sys
        old = sys.stdin
        sys.stdin = io.StringIO(json.dumps(event))
        try:
            mod.main()
        finally:
            sys.stdin = old

    def test_image_reads_weighted_not_raw(self):
        mod = _load()
        with tempfile.TemporaryDirectory() as d:
            mod.LOG_PATH = Path(d) / "anomalies.log"
            os.environ.pop("CLAUDE_ANOMALY_IGNORE", None)
            self._run(mod, {"tool_name": "Read", "session_id": "s", "cwd": d,
                            "tool_input": {"file_path": "/x/final-scheduling.png"},
                            "tool_response": {"data": "A" * 650_000}})
            self.assertFalse(mod.LOG_PATH.exists())

    def test_large_text_read_still_logged(self):
        mod = _load()
        with tempfile.TemporaryDirectory() as d:
            mod.LOG_PATH = Path(d) / "anomalies.log"
            self._run(mod, {"tool_name": "Read", "session_id": "s", "cwd": d,
                            "tool_input": {"file_path": "/x/big.json"},
                            "tool_response": {"data": "A" * 650_000}})
            self.assertTrue(mod.LOG_PATH.exists())


if __name__ == "__main__":
    unittest.main()
