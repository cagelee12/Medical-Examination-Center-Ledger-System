# -*- coding: utf-8 -*-
"""套餐记录后来加项目：实收 = 套餐打包价 + 加的项目。

业务原话：「这个人做了这个套餐，他想再加一个项目，总不能不让他加吧」——
所以后来手工加的项目按单价另收，套餐里那几项仍算在打包价里。

实现靠 `record_items.from_package` 标记来源：
- 套用套餐带出来的行 → 1，算在打包价内
- 之后手工添加的行 → 0，按 单价 × 数量 另收

历史数据（有打包价但明细没标记）按整条打包价处理，不能把明细再加一遍。
"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import app as appmod
from ledger.database import Database
from ledger.exporter import export_excel
from ledger.main_window import MainWindow


def _line(code, price, final, from_package=False):
    data = {"code": code, "quantity": 1, "unit_price_cents": price,
            "final_amount_cents": final}
    if from_package:
        data["from_package"] = True
    return data


class ChargeWithExtraItemsTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "extra.db")

    def tearDown(self):
        self._temp.cleanup()

    def _package_record(self, price=4700, package_price=8000):
        return self.db.create_record(
            "2026-11-12", "单位刷卡", "单位", "丁",
            [_line("chest", price, 800, from_package=True)],
            operator="李刻勤", charge_cents=package_price, package_name="健康证")

    def test_added_item_is_charged_on_top_of_package(self):
        rid = self._package_record()
        self.assertEqual(self.db.list_records()[0]["real_cents"], 8000, "只有套餐时是打包价")

        self.db.append_record_items(
            rid, new_items=[_line("lab", 11300, 2600)],
            actor={"id": 1, "name": "李刻勤", "is_admin": True})
        record = next(r for r in self.db.list_records() if r["id"] == rid)
        self.assertEqual(record["real_cents"], 8000 + 11300, "80 + 113 = 193")

    def test_record_without_package_uses_line_total(self):
        self.db.create_record("2026-11-12", "单位刷卡", "单位", "戊",
                              [_line("chest", 4700, 800), _line("lab", 11300, 2600)],
                              operator="李刻勤")
        self.assertEqual(self.db.list_records()[0]["real_cents"], 16000)

    def test_legacy_record_with_price_but_no_marks(self):
        """有打包价、明细却没标记（历史数据/导入）：整条按打包价，不能重复加明细。"""
        self.db.create_record("2026-11-12", "单位刷卡", "单位", "己",
                              [_line("chest", 4700, 800), _line("lab", 11300, 2600)],
                              operator="李刻勤", charge_cents=8000)
        self.assertEqual(self.db.list_records()[0]["real_cents"], 8000)

    def test_stats_split_package_and_extra(self):
        rid = self._package_record()
        self.db.append_record_items(
            rid, new_items=[_line("lab", 11300, 2600)],
            actor={"id": 1, "name": "李刻勤", "is_admin": True})
        data = self.db.stats_charge_overview()
        self.assertEqual(data["totals"]["charge_cents"], 19300)
        by_item = {x["item_name"]: x["charge_cents"] for x in data["items"]}
        self.assertEqual(by_item["化验"], 11300, "套餐外的化验按自己的单价")
        self.assertEqual(by_item["胸片"], 8000, "套餐内的胸片分摊打包价")

    def test_export_amount_matches(self):
        rid = self._package_record()
        self.db.append_record_items(
            rid, new_items=[_line("lab", 11300, 2600)],
            actor={"id": 1, "name": "李刻勤", "is_admin": True})
        path = Path(self._temp.name) / "out.xlsx"
        export_excel(self.db, path)
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True)
        try:
            sheet = wb["单位刷卡"]
            self.assertEqual(sheet["D2"].value, 193)
        finally:
            wb.close()


class EntryChargeTotalTests(unittest.TestCase):
    """登记页底部合计条：套餐价 + 套餐外项目。"""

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
        self.user = self.db.verify_user("李刻勤", "1234")
        self.win = MainWindow(self.db, self.user)

    def tearDown(self):
        for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
            timer = getattr(self.win, attr, None)
            if timer is not None:
                timer.stop()
        self.win.close()
        self._temp.cleanup()

    def test_total_grows_when_adding_outside_package(self):
        self.win.entry_charge_cents = 8000
        self.win.entry_lines = [_line("chest", 4700, 800, from_package=True)]
        self.assertEqual(self.win.entry_charge_total_cents(), 8000)

        self.win.entry_lines.append(_line("lab", 11300, 2600))
        self.assertEqual(self.win.entry_charge_total_cents(), 8000 + 11300)

    def test_legacy_price_only_record_keeps_package_price(self):
        self.win.entry_charge_cents = 8000
        self.win.entry_lines = [_line("chest", 4700, 800), _line("lab", 11300, 2600)]
        self.assertEqual(self.win.entry_charge_total_cents(), 8000,
                         "一行都没标来源时按整条打包价")


if __name__ == "__main__":
    unittest.main()
