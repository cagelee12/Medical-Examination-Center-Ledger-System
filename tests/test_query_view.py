# -*- coding: utf-8 -*-
"""记录查询页的列口径：顺序编号、单位/套餐、实收与实收合计。

四条都是前台提的具体要求：
1. 编号是"本次筛选结果里的第几条"，不是数据库 id——选某一天从 1 开始，
   选一段日期按时间从远到近往下编；
2. 「单位」列在单位为空时显示这一步套的套餐名（散客只有"健康证"这种说法）；
3. 新增「实收」列，底部给出实收合计；
4. 统计页把「本月」快捷档换成「今日」。
"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

import app as appmod
from ledger.database import Database
from ledger.main_window import MainWindow


def _line(price=5000, final=1000):
    return {"code": "chest", "quantity": 1, "unit_price_cents": price,
            "final_amount_cents": final}


class QueryViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "query.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        self.user = self.db.verify_user("李刻勤", "1234")
        self.win = MainWindow(self.db, self.user)

    def tearDown(self):
        for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
            timer = getattr(self.win, attr, None)
            if timer is not None:
                timer.stop()
        self.win.close()
        self.temp.cleanup()

    def _add(self, day, name, price=5000, final=1000, charge=None, package="", unit=""):
        return self.db.create_record(
            day, "单位刷卡", unit, name, [_line(price, final)],
            operator="李刻勤", charge_cents=charge, package_name=package)

    # ---------- 编号 ----------
    def test_numbers_restart_from_one_per_day(self):
        self._add("2026-11-01", "甲")
        self._add("2026-11-02", "乙")
        self._add("2026-11-02", "丙")

        self.win.query_start.setDate(QDate(2026, 11, 2))
        self.win.query_end.setDate(QDate(2026, 11, 2))
        self.win.refresh_records()

        self.assertEqual(self.win.query_table.rowCount(), 2)
        self.assertEqual(self.win.query_table.item(0, 0).text(), "1")
        self.assertEqual(self.win.query_table.item(1, 0).text(), "2")
        self.assertEqual(self.win.query_table.item(0, 4).text(), "乙")

    def test_numbers_follow_date_order_for_a_range(self):
        self._add("2026-11-03", "丙")
        self._add("2026-11-01", "甲")
        self._add("2026-11-02", "乙")

        self.win.refresh_records()
        dates = [self.win.query_table.item(r, 1).text()
                 for r in range(self.win.query_table.rowCount())]
        numbers = [self.win.query_table.item(r, 0).text()
                   for r in range(self.win.query_table.rowCount())]
        self.assertEqual(dates, sorted(dates), "列表按日期从远到近排")
        self.assertEqual(numbers, ["1", "2", "3"])

    # ---------- 单位 / 套餐 ----------
    def test_unit_column_falls_back_to_package_name(self):
        self._add("2026-11-02", "甲", package="健康证")
        self.win.refresh_records()
        self.assertEqual(self.win.query_table.item(0, 3).text(), "健康证")

    def test_unit_column_shows_both_when_present(self):
        self._add("2026-11-02", "甲", unit="某某公司", package="入职体检")
        self.win.refresh_records()
        # 套餐名本身常带括号，用间隔号分隔才不会嵌套两层括号
        self.assertEqual(self.win.query_table.item(0, 3).text(), "某某公司 · 入职体检")

    # ---------- 实收 ----------
    def test_charge_column_uses_package_price(self):
        self._add("2026-11-02", "甲", price=10000, charge=8000, package="健康证")
        self.win.refresh_records()
        self.assertEqual(self.win.query_table.item(0, 6).text(), "¥80.00")

    def test_charge_column_falls_back_to_price_sum(self):
        self._add("2026-11-02", "甲", price=10000)
        self.win.refresh_records()
        self.assertEqual(self.win.query_table.item(0, 6).text(), "¥100.00")

    def test_summary_shows_both_totals(self):
        self._add("2026-11-02", "甲", price=10000, final=3000, charge=8000)
        self._add("2026-11-02", "乙", price=5000, final=1000)
        self.win.refresh_records()
        summary = self.win.query_summary.text()
        self.assertIn("实收合计 ¥130.00", summary)
        self.assertIn("折后合计 ¥40.00", summary)

    # ---------- 统计页今日 ----------
    def test_today_range_button(self):
        self.win.apply_stats_range("today")
        today = QDate.currentDate()
        self.assertEqual(self.win.stats_start.date(), today)
        self.assertEqual(self.win.stats_end.date(), today)


if __name__ == "__main__":
    unittest.main()
