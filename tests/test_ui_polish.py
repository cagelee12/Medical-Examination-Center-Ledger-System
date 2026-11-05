"""UI 微调回归：日历「今天」按钮、标题 logo、数据页署名（2026-11-03）。"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

import app as appmod
from ledger.database import Database
from ledger.main_window import MainWindow, TodayJumpDateEdit


class UiPolishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _window(self, temp):
        db = Database(Path(temp) / "ui.db")
        window = MainWindow(db)
        window.setStyleSheet(appmod.STYLE)
        return window

    def test_date_edit_pops_current_month_and_has_today_button(self):
        widget = TodayJumpDateEdit(QDate(1900, 1, 1))
        today_button = widget.calendarWidget().findChild(QPushButton)
        self.assertIsNotNone(today_button, "日历面板必须有「今天」按钮")
        self.assertEqual(today_button.text(), "今天")

        widget._select_today()
        self.assertEqual(widget.date(), QDate.currentDate())

        # 显示页切到当前月份：currentPageChanged 之后的年月应等于今天
        page = widget.calendarWidget().monthShown(), widget.calendarWidget().yearShown()
        self.assertEqual(page, (QDate.currentDate().month(), QDate.currentDate().year()))

    def test_all_date_edits_keep_calendar_popup(self):
        """所有日期框必须保留日历弹层（曾因批量删 setCalendarPopup 导致下拉按钮消失）。"""
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            # stats_month_edit 是从未加入布局的遗留控件（统计页按月走日期区间），不参与可见性断言
            names = ("date_edit", "query_start", "query_end", "stats_start",
                     "stats_end", "export_start", "export_end")
            for name in names:
                widget = getattr(window, name)
                self.assertIsInstance(widget, TodayJumpDateEdit, f"{name} 应使用 TodayJumpDateEdit")
                self.assertTrue(widget.calendarPopup(), f"{name} 的日历弹层丢失")
                self.assertIsNotNone(
                    widget.calendarWidget().findChild(QPushButton, "todayButton"),
                    f"{name} 缺少「今天」按钮")
                self.assertFalse(widget.isHidden(), f"{name} 不该被隐藏")

    def test_header_shows_logo_before_new_title(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            titles = [lbl.text() for lbl in window.findChildren(QLabel, "appTitle")]
            self.assertEqual(titles, ["健康管理中心  台账系统"])
            logos = [lbl for lbl in window.findChildren(QLabel) if lbl.pixmap() is not None and not lbl.pixmap().isNull()]
            self.assertTrue(logos, "标题区应有 logo 图片")
            header = window.centralWidget().layout().itemAt(0).layout()
            first = header.itemAt(0).widget()
            self.assertIsInstance(first, QLabel)
            self.assertIsNotNone(first.pixmap() and not first.pixmap().isNull(),
                                  "标题区第一项应为 logo 图片")

    def test_data_tab_has_dev_signature(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            notes = [lbl.text() for lbl in window.findChildren(QLabel, "devNote")]
            self.assertIn("本软件为内部使用，严禁外传", notes)
            self.assertIn("体检中心：李刻勤，工号500", notes)


if __name__ == "__main__":
    unittest.main()
