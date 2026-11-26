# -*- coding: utf-8 -*-
"""统计页口径（2026-11-15 定稿）：实收只到「整单 / 按月」，项目层不摊实收。

定稿原因：实收是记录级的钱——套餐账就是一单 80，没有任何一个项目单独收过
"化验 77.94"。以前为了让三张表加总相等，把整单实收按标价占比分摊到项目行，
摊出来的是没有业务意义的数，前台看不懂也对不了账。现在：

    · 顶部合计、按月汇总 —— 整单实收（真实收入）
    · 各项目汇总 —— 笔数 / 数量 / 折后，只回答"哪些项目做得多"

仍然要求数据自洽，只是恒等式变了：

    Σ 按月实收 == 总计实收
    Σ 项目折后 == Σ 按月折后 == 总计折后
"""

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import app as appmod
from ledger.database import Database
from ledger.exporter import export_stats_excel
from ledger.main_window import MainWindow


def _seed(db):
    """两条账：一条带套餐打包价，一条按标价（且除不尽）。"""
    db.create_record("2026-11-01", "单位刷卡", "单位", "甲", [
        {"code": "general", "quantity": 1, "unit_price_cents": 2000, "final_amount_cents": 0},
        {"code": "chest", "quantity": 1, "unit_price_cents": 4000, "final_amount_cents": 1000},
        {"code": "lab", "quantity": 1, "unit_price_cents": 4000, "final_amount_cents": 2000},
    ], operator="李刻勤", charge_cents=8000, package_name="健康证")
    db.create_record("2026-11-02", "单位刷卡", "单位", "乙", [
        {"code": "general", "quantity": 1, "unit_price_cents": 3333, "final_amount_cents": 100},
        {"code": "chest", "quantity": 1, "unit_price_cents": 3333, "final_amount_cents": 100},
        {"code": "lab", "quantity": 1, "unit_price_cents": 3334, "final_amount_cents": 100},
    ], operator="李刻勤")


class ChargeOverviewTests(unittest.TestCase):
    """数据层：实收在整单与按月两层，项目层只有折后。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "s.db")

    def tearDown(self):
        self._temp.cleanup()

    def test_items_have_no_charge_field(self):
        """项目行不再提供实收——分摊值已经取消。"""
        _seed(self.db)
        data = self.db.stats_charge_overview()
        for item in data["items"]:
            self.assertNotIn("charge_cents", item,
                             "项目层不该再有实收（那是分摊出来的假数）")

    def test_package_price_counts_once_at_record_level(self):
        """套餐 80 只算一次：整单实收 80，不摊到项目上。"""
        self.db.create_record("2026-11-01", "单位刷卡", "单位", "甲", [
            {"code": "general", "quantity": 1, "unit_price_cents": 2000, "final_amount_cents": 0},
            {"code": "chest", "quantity": 1, "unit_price_cents": 4000, "final_amount_cents": 0},
            {"code": "lab", "quantity": 1, "unit_price_cents": 4000, "final_amount_cents": 0},
        ], operator="李刻勤", charge_cents=8000)
        data = self.db.stats_charge_overview()
        self.assertEqual(data["totals"]["charge_cents"], 8000)
        self.assertEqual(data["months"][0]["charge_cents"], 8000)

    def test_without_charge_equals_price_sum(self):
        self.db.create_record("2026-11-01", "单位刷卡", "单位", "甲", [
            {"code": "chest", "quantity": 2, "unit_price_cents": 5000, "final_amount_cents": 0},
        ], operator="李刻勤")
        data = self.db.stats_charge_overview()
        self.assertEqual(data["totals"]["charge_cents"], 10000)

    def test_month_and_total_charge_agree(self):
        """按月实收加总 == 总计实收（这条恒等式仍然成立）。"""
        _seed(self.db)
        data = self.db.stats_charge_overview()
        by_months = sum(x["charge_cents"] for x in data["months"])
        self.assertEqual(by_months, data["totals"]["charge_cents"])
        self.assertEqual(data["totals"]["charge_cents"], 8000 + 10000)

    def test_item_final_sums_to_total_final(self):
        """项目折后加总 == 总计折后。"""
        _seed(self.db)
        data = self.db.stats_charge_overview()
        by_items = sum(x["final_cents"] for x in data["items"])
        self.assertEqual(by_items, data["totals"]["final_cents"])
        self.assertEqual(by_items, 0 + 1000 + 2000 + 100 + 100 + 100)

    def test_item_counts_and_quantities(self):
        _seed(self.db)
        data = self.db.stats_charge_overview()
        counts = {x["item_name"]: (x["record_count"], x["total_quantity"])
                  for x in data["items"]}
        self.assertEqual(counts, {"普检": (2, 2), "胸片": (2, 2), "化验": (2, 2)})

    def test_range_filter_applies(self):
        _seed(self.db)
        only_first = self.db.stats_charge_overview("2026-11-01", "2026-11-01")
        self.assertEqual(only_first["totals"]["charge_cents"], 8000)
        self.assertEqual(only_first["totals"]["record_count"], 1)


class StatsPageTests(unittest.TestCase):
    """界面：两张表，项目层不出现实收。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "ui.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        user = self.db.verify_user("李刻勤", "1234")
        _seed(self.db)
        self.win = MainWindow(self.db, user)
        self.win.apply_stats_range(0)      # 全部
        self.win.refresh_stats()
        self.app.processEvents()

    def tearDown(self):
        for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
            timer = getattr(self.win, attr, None)
            if timer is not None:
                timer.stop()
        self.win.close()
        self._temp.cleanup()

    def test_item_table_has_four_columns(self):
        table = self.win.stats_item_table
        headers = [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())]
        self.assertEqual(headers, ["项目", "笔数", "数量合计", "折后合计（元）"])
        self.assertNotIn("实收", "".join(headers), "项目层不该有实收列")

    def test_detail_table_is_gone(self):
        """「项目明细」整块移除：既不是实际收入，也没有追溯价值。"""
        self.assertFalse(hasattr(self.win, "stats_detail_table"))
        self.assertFalse(hasattr(self.win, "stats_detail_title"))

    def test_summary_keeps_charge(self):
        """顶部合计仍然给实收——那是真的整单收入。"""
        text = self.win.stats_summary.text()
        self.assertIn("实收合计 ¥180.00", text)
        self.assertIn("折后合计 ¥33.00", text)

    def test_item_total_is_final_only(self):
        self.assertIn("折后 ¥33.00", self.win.stats_item_total.text())
        self.assertNotIn("实收", self.win.stats_item_total.text())

    def test_item_final_column_sums_to_total(self):
        table = self.win.stats_item_table
        total = 0
        for row in range(table.rowCount()):
            text = table.item(row, 3).text()
            total += int(round(float(text.replace("¥", "").replace(",", "")) * 100))
        self.assertEqual(total, 3300)

    def test_month_table_keeps_charge(self):
        self.assertEqual(self.win.stats_month_table.horizontalHeaderItem(2).text(),
                         "实收合计（元）")

    def test_export_has_two_sheets_and_no_charge_column_for_items(self):
        path = Path(self._temp.name) / "stats.xlsx"
        export_stats_excel(self.db, path)
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True)
        try:
            self.assertEqual(wb.sheetnames, ["各项目汇总", "按月汇总"])
            sheet = wb["各项目汇总"]
            self.assertEqual(sheet["D1"].value, "折后合计（元）")
            self.assertEqual(sheet.cell(sheet.max_row, 4).value, 33)
            month = wb["按月汇总"]
            self.assertEqual(month["C1"].value, "实收合计（元）")
            self.assertEqual(month.cell(month.max_row, 3).value, 180)
        finally:
            wb.close()


if __name__ == "__main__":
    unittest.main()
