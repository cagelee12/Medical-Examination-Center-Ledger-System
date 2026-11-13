# -*- coding: utf-8 -*-
"""统计页一律按「实收」口径：汇总、按月、明细三张表必须互相对得上。

实收是记录级金额（套餐打包价优先，否则 Σ单价×数量）。项目维度没有自己的实收，
只能按标价占比分摊，尾差补给该记录最后一行。下面这条恒等式是核心：

    Σ 项目实收 == Σ 按月实收 == Σ 明细实收 == 总计实收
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
    """数据层：分摊与恒等式。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "s.db")

    def tearDown(self):
        self._temp.cleanup()

    def test_package_charge_is_split_by_price(self):
        """实收 80、标价 20/40/40 → 分摊 16/32/32。"""
        self.db.create_record("2026-11-01", "单位刷卡", "单位", "甲", [
            {"code": "general", "quantity": 1, "unit_price_cents": 2000, "final_amount_cents": 0},
            {"code": "chest", "quantity": 1, "unit_price_cents": 4000, "final_amount_cents": 0},
            {"code": "lab", "quantity": 1, "unit_price_cents": 4000, "final_amount_cents": 0},
        ], operator="李刻勤", charge_cents=8000)
        data = self.db.stats_charge_overview()
        shares = {x["item_name"]: x["charge_cents"] for x in data["items"]}
        self.assertEqual(shares, {"普检": 1600, "胸片": 3200, "化验": 3200})
        self.assertEqual(data["totals"]["charge_cents"], 8000)

    def test_without_charge_equals_price_sum(self):
        self.db.create_record("2026-11-01", "单位刷卡", "单位", "甲", [
            {"code": "chest", "quantity": 2, "unit_price_cents": 5000, "final_amount_cents": 0},
        ], operator="李刻勤")
        data = self.db.stats_charge_overview()
        self.assertEqual(data["totals"]["charge_cents"], 10000)

    def test_remainder_goes_to_last_line(self):
        """100 元三行 33.33/33.33/33.34：分摊不能丢分。"""
        _seed(self.db)
        data = self.db.stats_charge_overview()
        total = data["totals"]["charge_cents"]
        self.assertEqual(total, 8000 + 10000)
        self.assertEqual(sum(x["charge_cents"] for x in data["items"]), total)

    def test_three_views_agree(self):
        _seed(self.db)
        data = self.db.stats_charge_overview()
        by_items = sum(x["charge_cents"] for x in data["items"])
        by_months = sum(x["charge_cents"] for x in data["months"])
        by_lines = sum(x["share_cents"] for x in data["lines"])
        self.assertEqual(by_items, by_months)
        self.assertEqual(by_months, by_lines)
        self.assertEqual(by_lines, data["totals"]["charge_cents"])

    def test_range_filter_applies(self):
        _seed(self.db)
        only_first = self.db.stats_charge_overview("2026-11-01", "2026-11-01")
        self.assertEqual(only_first["totals"]["charge_cents"], 8000)
        self.assertEqual(only_first["totals"]["record_count"], 1)


class StatsPageTests(unittest.TestCase):
    """界面：三张表显示的是实收，且与总计一致。"""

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

    def test_headers_use_charge(self):
        self.assertEqual(self.win.stats_item_table.horizontalHeaderItem(3).text(),
                         "实收合计（元）")
        self.assertEqual(self.win.stats_month_table.horizontalHeaderItem(2).text(),
                         "实收合计（元）")
        self.assertIn("实收合计", self.win.stats_summary.text())

    def test_summary_matches_item_total_row(self):
        # 合计挂在卡片标题行（表格里的合计行会被裁，已移除）
        self.assertIn("实收 ¥180.00", self.win.stats_item_total.text())
        self.assertIn("实收合计 ¥180.00", self.win.stats_summary.text())

    def test_month_total_matches(self):
        self.assertEqual(self.win.stats_month_table.item(0, 2).text(), "¥180.00")

    def test_detail_total_equals_item_row(self):
        """点选一个项目后，明细里分摊到的实收加总 === 该项目行的实收。"""
        for row in range(self.win.stats_item_table.rowCount()):
            self.win.stats_item_table.selectRow(row)
            self.app.processEvents()
            row_total = self.win.stats_item_table.item(row, 3).text()
            detail_rows = self.win.stats_detail_table.rowCount()
            detail_sum = 0
            for r in range(detail_rows):
                text = self.win.stats_detail_table.item(r, 6).text()
                detail_sum += int(round(float(text.replace("¥", "").replace(",", "")) * 100))
            self.assertEqual(f"¥{detail_sum / 100:,.2f}", row_total)

    def test_export_matches_page(self):
        path = Path(self._temp.name) / "stats.xlsx"
        export_stats_excel(self.db, path)
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True)
        try:
            sheet = wb["各项目汇总"]
            self.assertEqual(sheet["D1"].value, "实收合计（元）")
            self.assertEqual(sheet.cell(sheet.max_row, 4).value, 180)
            month = wb["按月汇总"]
            self.assertEqual(month["C1"].value, "实收合计（元）")
        finally:
            wb.close()


if __name__ == "__main__":
    unittest.main()
