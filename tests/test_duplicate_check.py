"""查重（发现同客户）的触发范围：只认「同一天 + 同单位 + 同姓名」。

前台曾反映"不是同一天的人也弹窗"。实测下来匹配条件本身是精确同一天，
真正会让人误判的是两件事，都在这里钉住：

1. 弹窗文案以前写死"今天"、表格也没有日期列，补录历史日期时看不出是哪一天；
2. 自动保存（500ms 防抖）也会弹窗，可能抢在前台改日期之前跳出来打断录入。
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QTableWidget

from ledger.database import Database
from ledger.main_window import DuplicateCustomerDialog, MainWindow


def line():
    return {"code": "chest", "quantity": 1, "unit_price_cents": 4700,
            "final_amount_cents": 800, "from_package": False}


class DuplicateScopeTests(unittest.TestCase):
    """只有同一天的同名同单位才弹窗。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        import app as appmod
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "dup.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        self.user = self.db.verify_user("李刻勤", "1234")
        self._patches = [
            mock.patch.object(QMessageBox, "information", return_value=QMessageBox.Ok),
            mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok),
            mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No),
        ]
        for patch in self._patches:
            patch.start()
        self.win = MainWindow(self.db, self.user)
        self.pops = []

    def tearDown(self):
        for patch in self._patches:
            patch.stop()
        for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
            timer = getattr(self.win, attr, None)
            if timer is not None:
                timer.stop()
        self.win.close()
        self._temp.cleanup()

    def _hook(self):
        """记录弹窗次数，并一律选「另开一条」。"""
        pops = self.pops

        def fake_exec(dialog):
            pops.append(dialog)
            dialog.choice = "new"
            return 0

        original = DuplicateCustomerDialog.exec
        DuplicateCustomerDialog.exec = fake_exec
        self.addCleanup(setattr, DuplicateCustomerDialog, "exec", original)

    def _fill(self, day, unit, name):
        self.win.new_record()
        self.win.date_edit.setDate(QDate.fromString(day, "yyyy-MM-dd"))
        self.win.channel_combo.setCurrentIndex(
            self.win.channel_combo.findData("单位刷卡"))
        self.win.unit_edit.setText(unit)
        self.win.name_edit.setText(name)
        self.win.entry_lines = [line()]
        self.win.refresh_entry_table()

    # ---------- 匹配范围 ----------

    def test_other_day_does_not_pop_up(self):
        """不同日期：同名同单位也不该弹窗，直接新建。"""
        self.db.create_record("2026-11-12", "单位刷卡", "甲公司", "张三",
                              [line()], operator="李刻勤")
        self._hook()
        self._fill("2026-11-13", "甲公司", "张三")
        self.win.manual_save_record()

        self.assertEqual(self.pops, [], "跨天不该弹窗")
        self.assertEqual(len(self.db.list_records()), 2, "应当直接新建一条")

    def test_same_day_pops_up(self):
        """同一天 + 同单位 + 同姓名：弹窗。"""
        self.db.create_record("2026-11-12", "单位刷卡", "甲公司", "张三",
                              [line()], operator="李刻勤")
        self._hook()
        self._fill("2026-11-12", "甲公司", "张三")
        self.win.manual_save_record()

        self.assertEqual(len(self.pops), 1)

    def test_same_day_different_unit_does_not_pop_up(self):
        self.db.create_record("2026-11-12", "单位刷卡", "甲公司", "张三",
                              [line()], operator="李刻勤")
        self._hook()
        self._fill("2026-11-12", "乙公司", "张三")
        self.win.manual_save_record()

        self.assertEqual(self.pops, [])

    def test_same_day_different_name_does_not_pop_up(self):
        self.db.create_record("2026-11-12", "单位刷卡", "甲公司", "张三",
                              [line()], operator="李刻勤")
        self._hook()
        self._fill("2026-11-12", "甲公司", "李四")
        self.win.manual_save_record()

        self.assertEqual(self.pops, [])

    def test_find_similar_records_filters_by_date(self):
        """数据层只回同一天的记录。"""
        self.db.create_record("2026-11-12", "单位刷卡", "甲公司", "张三",
                              [line()], operator="李刻勤")
        self.db.create_record("2026-11-11", "单位刷卡", "甲公司", "张三",
                              [line()], operator="李刻勤")

        hits = self.db.find_similar_records("2026-11-12", "甲公司", "张三")
        self.assertEqual([h["record_date"] for h in hits], ["2026-11-12"])

    # ---------- 弹窗本身要说清是哪一天 ----------

    def test_dialog_shows_the_actual_date(self):
        """文案与表格都要写明日期，不能只写"今天"。"""
        self.db.create_record("2026-11-10", "单位刷卡", "甲公司", "张三",
                              [line()], operator="李刻勤")
        matches = self.db.find_similar_records("2026-11-10", "甲公司", "张三")
        dialog = DuplicateCustomerDialog(matches)
        self.addCleanup(dialog.close)

        texts = [w.text() for w in dialog.findChildren(QLabel) if w.text()]
        self.assertIn("2026-11-10", texts[0], "标题要写出具体日期")
        self.assertNotIn("今天", texts[0], "补录历史日期时写「今天」会误导")

        table = dialog.findChildren(QTableWidget)[0]
        headers = [table.horizontalHeaderItem(c).text()
                   for c in range(table.columnCount())]
        self.assertIn("日期", headers)
        self.assertEqual(table.item(0, headers.index("日期")).text(), "2026-11-10")

    # ---------- 自动保存不打断录入 ----------

    def test_autosave_defers_instead_of_popping(self):
        """自动保存遇到同客户：不弹窗、不写库、给出提示。"""
        self.db.create_record("2026-11-12", "单位刷卡", "甲公司", "张三",
                              [line()], operator="李刻勤")
        self._hook()
        self._fill("2026-11-12", "甲公司", "张三")
        self.win.mark_entry_dirty()

        loop = QEventLoop()
        QTimer.singleShot(900, loop.quit)
        loop.exec()

        self.assertEqual(self.pops, [], "自动保存不该弹窗打断录入")
        self.assertEqual(len(self.db.list_records()), 1, "自动保存也不该静默新建")
        self.assertIn("立即保存", self.win.autosave_label.text())

    def test_manual_save_still_pops_after_autosave_deferred(self):
        """自动保存让位之后，点「立即保存」仍然会问。"""
        self.db.create_record("2026-11-12", "单位刷卡", "甲公司", "张三",
                              [line()], operator="李刻勤")
        self._hook()
        self._fill("2026-11-12", "甲公司", "张三")
        result = self.win._save_record_now(interactive=False)
        self.assertEqual(self.pops, [])
        from ledger.main_window import SAVE_FAIL
        self.assertEqual(result, SAVE_FAIL)

        self.win.manual_save_record()
        self.assertEqual(len(self.pops), 1, "手动保存必须重新问")
        self.assertEqual(len(self.db.list_records()), 2)


if __name__ == "__main__":
    unittest.main()
