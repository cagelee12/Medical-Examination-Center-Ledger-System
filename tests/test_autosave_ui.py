import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from ledger.database import Database
from ledger.main_window import MainWindow


class AutosaveUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_new_record_and_edits_are_autosaved_without_dialogs(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "autosave.db")
            window = MainWindow(db)
            window.name_edit.setText("自动保存测试")
            window.unit_edit.setText("自动保存单位")
            window.item_combo.setCurrentIndex(window.item_combo.findData("doppler"))
            window.add_entry_line()
            # 期望金额跟着价格表的默认返款走，价格调整时这条测试不需要改
            expected = next(x for x in db.get_items() if x["code"] == "doppler")["refund_cents"]

            window._autosave_timeout()
            self.assertEqual(window.current_record_id, 1)
            self.assertFalse(window.entry_dirty)
            self.assertEqual(db.get_record(1)["total_cents"], expected)

            window.name_edit.setText("关闭前保存")
            window._autosave_timeout()
            window.close()
            self.assertEqual(len(db.list_records()), 1)
            self.assertEqual(db.list_records()[0]["name"], "关闭前保存")
            self.assertEqual(db.list_records()[0]["total_cents"], expected)


if __name__ == "__main__":
    unittest.main()
