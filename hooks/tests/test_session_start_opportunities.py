import sys, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "hooks"))
sys.path.insert(0, str(REPO / "lib"))


class TestOppSurface(unittest.TestCase):
    def test_helper_returns_list_and_never_raises(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ss", REPO / "hooks" / "session-start.py")
        ss = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ss)
        lines = ss.opportunities_section(top=3)
        self.assertIsInstance(lines, list)  # [] when nothing/over-threshold; never raises


if __name__ == "__main__":
    unittest.main()
