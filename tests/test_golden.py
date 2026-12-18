# -*- coding: utf-8 -*-
"""金标准指纹回归：本机有真实账库时，数字各处必须与固定指纹一致。"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ledger.database import Database  # noqa: E402
from tools import golden_check  # noqa: E402


class GoldenFingerprintTests(unittest.TestCase):
    def test_real_ledger_matches_golden_fingerprint(self):
        db_path = golden_check.default_real_db()
        if not db_path.is_file():
            self.skipTest("本机无金标准库")
        expected = golden_check.load_expected()
        with tempfile.TemporaryDirectory() as tmp:
            copy_path = Path(tmp) / "golden_copy.db"
            shutil.copy2(db_path, copy_path)
            db = Database(copy_path)
            issues = golden_check.check_database(db, expected)
        self.assertEqual(issues, [], "金标准指纹不一致：\n" + "\n".join(issues))


if __name__ == "__main__":
    unittest.main()
