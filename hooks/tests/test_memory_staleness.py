#!/usr/bin/env python3
"""Tests for the memory anti-staleness surfacer (Persistent Memory).

Covers: parse_frontmatter picking up `verified` + `volatility`, and the pure
`stale_facts()` selector that flags high-volatility facts whose verified date
is missing/unparseable or older than the TTL. Pure stdlib, offline.
"""
import datetime as dt
import importlib.util
import unittest
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("memory_lib", str(HOOKS_DIR / "memory_lib.py"))
ml = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ml)

TODAY = dt.date(2026, 6, 9)


def _fm(verified="", volatility=""):
    """Build a frontmatter block with optional verified/volatility under metadata."""
    lines = ["---", "name: x", "description: d", "metadata:", "  type: project"]
    if volatility:
        lines.append(f"  volatility: {volatility}")
    if verified:
        lines.append(f"  verified: {verified}")
    lines += ["---", "body"]
    return "\n".join(lines)


class TestFrontmatterFields(unittest.TestCase):
    def test_parses_verified_and_volatility(self):
        fm = ml.parse_frontmatter(_fm(verified="2026-06-01", volatility="high"))
        self.assertEqual(fm["verified"], "2026-06-01")
        self.assertEqual(fm["volatility"], "high")

    def test_defaults_empty_when_absent(self):
        fm = ml.parse_frontmatter(_fm())
        self.assertEqual(fm["verified"], "")
        self.assertEqual(fm["volatility"], "")

    def test_volatility_lowercased(self):
        fm = ml.parse_frontmatter(_fm(volatility="HIGH"))
        self.assertEqual(fm["volatility"], "high")


class TestStaleFacts(unittest.TestCase):
    def _fact(self, **kw):
        base = {"name": "f", "filename": "f.md", "volatility": "", "verified": ""}
        base.update(kw)
        return base

    def test_high_and_old_is_stale(self):
        f = self._fact(volatility="high", verified="2026-05-01")  # 39d old
        out = ml.stale_facts([f], today=TODAY, ttl_days=14)
        self.assertEqual([x["name"] for x in out], ["f"])

    def test_high_and_fresh_is_not_stale(self):
        f = self._fact(volatility="high", verified="2026-06-05")  # 4d old
        out = ml.stale_facts([f], today=TODAY, ttl_days=14)
        self.assertEqual(out, [])

    def test_high_and_missing_date_is_stale(self):
        f = self._fact(volatility="high", verified="")
        out = ml.stale_facts([f], today=TODAY, ttl_days=14)
        self.assertEqual([x["name"] for x in out], ["f"])

    def test_high_and_unparseable_date_is_stale(self):
        f = self._fact(volatility="high", verified="last tuesday")
        out = ml.stale_facts([f], today=TODAY, ttl_days=14)
        self.assertEqual([x["name"] for x in out], ["f"])

    def test_low_volatility_never_stale(self):
        f = self._fact(volatility="low", verified="2020-01-01")
        out = ml.stale_facts([f], today=TODAY, ttl_days=14)
        self.assertEqual(out, [])

    def test_unset_volatility_never_stale(self):
        # backward-compat: the 70+ existing un-stamped memories must NOT all flag
        f = self._fact(volatility="", verified="")
        out = ml.stale_facts([f], today=TODAY, ttl_days=14)
        self.assertEqual(out, [])

    def test_boundary_exactly_ttl_not_stale(self):
        f = self._fact(volatility="high", verified="2026-05-26")  # exactly 14d
        out = ml.stale_facts([f], today=TODAY, ttl_days=14)
        self.assertEqual(out, [])

    def test_never_raises_on_garbage(self):
        # malformed fact dicts must not crash the session-start surface
        self.assertEqual(ml.stale_facts([{}, None, 7], today=TODAY), [])

    def test_verified_with_inline_comment_not_falsely_stale(self):
        # a YAML inline comment on a FRESH verified date must not parse-fail
        # into a false "stale" flag (fail toward quiet, not noise)
        f = self._fact(volatility="high", verified="2026-06-05  # re-checked after audit")
        out = ml.stale_facts([f], today=TODAY, ttl_days=14)
        self.assertEqual(out, [])

    def test_verified_datetime_token_tolerated(self):
        # accidental datetime form still yields the date; fresh => not stale
        f = self._fact(volatility="high", verified="2026-06-05T00:00:00Z")
        out = ml.stale_facts([f], today=TODAY, ttl_days=14)
        self.assertEqual(out, [])


if __name__ == "__main__":
    unittest.main()
