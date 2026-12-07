"""Task 18 (audit C): the global CLAUDE.md loads into every session. It was
46 KB (~11.5k tokens), ~60% dated narrative, said "Opus" twelve times and
named agents only the evo box can load. Rules only, under 16 KB."""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TEXT = (REPO / "CLAUDE.md").read_text(encoding="utf-8")

# Escape hatches a session must be able to find without opening INVENTORY.md.
ESCAPES = ["CLAUDE_RAW_MEDIA", "CLAUDE_RAW_BIGDEF", "CLAUDE_RAW_BUILD", "CLAUDE_RAW_BIGSOURCE",
           "CLAUDE_RAW_DIGEST", "CLAUDE_LFETCH_BYPASS", "CLAUDE_SEARCH_BYPASS", "CLAUDE_REVIEW_SKIP",
           "CLAUDE_EAS_CLOUD_OK", "CLAUDE_STASH_OK", "CLAUDE_DOTFILES_MAIN_OK", "CLAUDE_CRONTAB_OK", "CLAUDE_RED_MERGE_OK", "CLAUDE_STALE_DOCS_OK", "CLAUDE_COMPACT_SNAPSHOT_OFF"]


class TestClaudeMdBudget(unittest.TestCase):
    def test_size_budget(self):
        self.assertLessEqual(len(TEXT.encode("utf-8")), 16384, f"{len(TEXT.encode())} bytes")

    def test_no_model_name_pinned(self):
        self.assertNotIn("Opus", TEXT)

    def test_no_evo_only_agent_paths(self):
        self.assertNotIn("/home/dev/projects/.claude/agents", TEXT)

    def test_points_at_generated_inventory(self):
        self.assertIn("docs/INVENTORY.md", TEXT)

    def test_escape_hatches_listed(self):
        missing = [e for e in ESCAPES if e not in TEXT]
        self.assertEqual(missing, [])

    def test_no_dated_changelog_lines(self):
        # "(2026-06-22: …)" style parentheticals and "Corrected 2026-…" lines are history, not rules
        self.assertEqual(re.findall(r"Corrected 2026-\d\d-\d\d", TEXT), [])
        self.assertLessEqual(len(re.findall(r"\b2026-\d\d-\d\d\b", TEXT)), 3)


if __name__ == "__main__":
    unittest.main()
