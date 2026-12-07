#!/usr/bin/env python3
"""RED→GREEN tests for telemetry.py outcome/detail capture."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
TELEMETRY = HOOKS_DIR / "telemetry.py"


class TestTelemetry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()

    def tearDown(self):
        os.unlink(self.tmp.name)

    def _run(self, event: dict):
        env = dict(os.environ, CLAUDE_USAGE_DB=self.tmp.name)
        p = subprocess.run(
            [sys.executable, str(TELEMETRY)],
            input=json.dumps(event),
            text=True,
            capture_output=True,
            env=env,
        )
        self.assertEqual(p.returncode, 0, p.stderr)

    def _last(self):
        conn = sqlite3.connect(self.tmp.name)
        try:
            return conn.execute(
                "SELECT tool_name, success, outcome, detail FROM tool_calls ORDER BY id DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()

    def test_error_response_sets_outcome_error(self):
        self._run({"tool_name": "Bash", "tool_response": {"error": "boom"}})
        tool, success, outcome, detail = self._last()
        self.assertEqual((tool, success, outcome), ("Bash", 0, "error"))

    def test_success_default(self):
        self._run({"tool_name": "Read", "tool_response": {"ok": True}})
        tool, success, outcome, detail = self._last()
        self.assertEqual((success, outcome), (1, "success"))

    def test_skill_name_captured_in_detail(self):
        self._run({"tool_name": "Skill", "tool_input": {"skill": "investigate"}})
        tool, success, outcome, detail = self._last()
        self.assertEqual(tool, "Skill")
        self.assertEqual(detail, "investigate")

    def test_agent_subagent_type_captured(self):
        self._run(
            {"tool_name": "Agent", "tool_input": {"subagent_type": "reviewer"}}
        )
        _, _, _, detail = self._last()
        self.assertEqual(detail, "reviewer")

    # --- VERIFY observability: classify Bash verify/build commands ---
    # Stage-5 (VERIFY) is invisible in telemetry because it runs through the
    # Bash CLI, which is logged only as tool_name='Bash'. Classify the command
    # head into a small controlled vocabulary stored in `detail` (never the raw
    # command — it can carry secrets).

    def _detail_of_bash(self, command):
        self._run({"tool_name": "Bash", "tool_input": {"command": command}})
        _, _, _, detail = self._last()
        return detail

    def test_bash_playwright_classified_e2e(self):
        self.assertEqual(self._detail_of_bash("pnpm playwright test --grep booking"), "verify:e2e")

    def test_bash_maestro_classified(self):
        self.assertEqual(self._detail_of_bash("maestro test .maestro/flows"), "verify:maestro")

    def test_bash_vitest_classified_unit(self):
        self.assertEqual(self._detail_of_bash("pnpm vitest run packages/domain"), "verify:unit")

    def test_bash_typecheck_before_build(self):
        # 'typecheck' must win over the generic build matcher.
        self.assertEqual(self._detail_of_bash("pnpm typecheck"), "verify:typecheck")

    def test_bash_eas_build_classified(self):
        self.assertEqual(self._detail_of_bash("eas build --platform ios --profile preview"), "build:eas")

    def test_bash_simctl_classified_ios(self):
        self.assertEqual(self._detail_of_bash("xcrun simctl boot 'iPhone 17 Pro'"), "verify:ios")

    def test_bash_rls_sql_classified(self):
        self.assertEqual(
            self._detail_of_bash('psql "$DATABASE_URL" -f supabase/tests/rls.sql'),
            "verify:rls",
        )

    def test_bash_monorepo_run_test_forms_classified(self):
        # The common monorepo/script forms must be visible, not just bare 'pnpm test'.
        for cmd in ("npm run test", "turbo run test", "pnpm run test:unit", "bun test x"):
            self.assertEqual(self._detail_of_bash(cmd), "verify:unit", cmd)

    def test_bash_non_verify_command_stays_unlabeled(self):
        # A plain command must NOT be misclassified (preserves prior behavior).
        self.assertIsNone(self._detail_of_bash("git status && ls -la"))

    def test_bash_secret_command_not_stored_raw(self):
        # Only the classified verb is stored — never the command text.
        detail = self._detail_of_bash("DATABASE_URL=postgres://u:SECRET@h/db pnpm test")
        self.assertEqual(detail, "verify:unit")
        self.assertNotIn("SECRET", detail or "")

    # --- FAILURE visibility (#4): the "26,647 success / 1 error" blind floor ---
    # telemetry hooked only PostToolUse and derived error from tool_response.error,
    # so a failing Bash/build fired PostToolUseFailure — which nothing recorded.

    def _row_event_outcome(self):
        conn = sqlite3.connect(self.tmp.name)
        try:
            return conn.execute(
                "SELECT event, tool_name, success, outcome, detail "
                "FROM tool_calls ORDER BY id DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()

    def test_posttoolusefailure_forces_error_outcome(self):
        # No tool_response.error key — under the OLD logic this logged as success.
        # The event name alone must force outcome='error'.
        self._run({"tool_name": "Bash",
                   "hook_event_name": "PostToolUseFailure",
                   "tool_response": {"stdout": "1 test failed"}})
        event, tool, success, outcome, _ = self._row_event_outcome()
        self.assertEqual((event, tool, success, outcome),
                         ("PostToolUseFailure", "Bash", 0, "error"))

    def test_stopfailure_recorded_with_error_type_detail(self):
        self._run({"hook_event_name": "StopFailure", "error_type": "rate_limit"})
        event, _, success, outcome, detail = self._row_event_outcome()
        self.assertEqual((event, success, outcome, detail),
                         ("StopFailure", 0, "error", "rate_limit"))

    def test_bash_deps_install_classified(self):
        self.assertEqual(self._detail_of_bash("pnpm install --frozen-lockfile"), "deps:install")
        self.assertEqual(self._detail_of_bash("npm install"), "deps:install")

    def test_bash_pod_install_classified(self):
        self.assertEqual(self._detail_of_bash("cd ios && pod install"), "deps:pod")


if __name__ == "__main__":
    unittest.main(verbosity=2)
