import importlib.util, sys, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "lib"))


class TestGirthSection(unittest.TestCase):
    def test_returns_list_never_raises(self):
        spec = importlib.util.spec_from_file_location(
            "ss", REPO / "hooks" / "session-start.py")
        ss = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ss)
        self.assertIsInstance(ss.session_girth_section(), list)


if __name__ == "__main__":
    unittest.main()
