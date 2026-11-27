import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from tools.export_playbook import render  # noqa: E402


class PlaybookDocTest(unittest.TestCase):
    def test_playbook_md_matches_code(self):
        doc = REPO_ROOT / "docs" / "PLAYBOOK.md"
        self.assertTrue(doc.exists(), "docs/PLAYBOOK.md 缺失，先跑 tools/export_playbook.py")
        self.assertEqual(doc.read_text(encoding="utf-8"), render(),
                         "PLAYBOOK.md 与 advice.py 不一致，重跑 tools/export_playbook.py")


if __name__ == "__main__":
    unittest.main()
