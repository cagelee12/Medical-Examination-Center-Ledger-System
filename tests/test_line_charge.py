# -*- coding: utf-8 -*-
"""每一行可以单独填「实收」：单价是定价，实收是实际收到的钱。

业务背景：不参与医保的检查，实际收费比价格表上的定价低。所以
「实收」不能由「单价 × 数量」推出来，必须能单独填、单独存。

规则：
- 行实收填了 → 就用它；
- 没填（NULL）→ 退回「单价 × 数量」（历史数据、导入数据都是这种）；
- 整单实收 = 套餐打包价 + Σ(套餐外各行的实收)。
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

import app as appmod
from ledger.database import Database, line_charge_cents
from ledger.exporter import export_excel
from ledger.main_window import MainWindow


def line(code, price, final, charge=None, package=False):
    data = {"code": code, "quantity": 1, "unit_price_cents": price,
            "final_amount_cents": final}
    if charge is not None:
        data["charge_cents"] = charge
    if package:
        data["from_package"] = True
    return data


class LineChargeCalcTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "lc.db")

    def tearDown(self):
        self._temp.cleanup()

    def test_line_charge_falls_back_to_price(self):
        self.assertEqual(line_charge_cents({"unit_price_cents": 11300, "quantity": 2}), 22600)
        self.assertEqual(
            line_charge_cents({"unit_price_cents": 11300, "quantity": 2, "charge_cents": 20000}),
            20000, "填了实收就以它为准")

    def test_record_total_uses_line_charge(self):
        rid = self.db.create_record(
            "2026-11-13", "单位刷卡", "单位", "甲",
            [line("lab", 11300, 2600, charge=10000)], operator="李刻勤")
        self.assertEqual(self.db.list_records()[0]["real_cents"], 10000)
        self.assertEqual(line_charge_cents(self.db.get_record(rid)["items"][0]), 10000)

    def test_package_plus_discounted_extra(self):
        """套餐 80 + 加项（定价 25、实收 20）= 100。"""
        rid = self.db.create_record(
            "2026-11-13", "单位刷卡", "单位", "乙",
            [line("lab", 11300, 2600, package=True)],
            operator="李刻勤", charge_cents=8000, package_name="健康证")
        self.db.append_record_items(
            rid, new_items=[line("ecg", 2500, 300, charge=2000)],
            actor={"id": 1, "name": "李刻勤", "is_admin": True})
        self.assertEqual(self.db.list_records()[0]["real_cents"], 10000)

    def test_null_charge_keeps_old_behaviour(self):
        """没填实收的老数据，仍然按单价 × 数量算。"""
        self.db.create_record("2026-11-13", "单位刷卡", "单位", "丙",
                              [line("lab", 11300, 2600)], operator="李刻勤")
        self.assertEqual(self.db.list_records()[0]["real_cents"], 11300)

    def test_export_matches_line_charge(self):
        self.db.create_record("2026-11-13", "单位刷卡", "单位", "丁",
                              [line("lab", 11300, 2600, charge=9000)], operator="李刻勤")
        path = Path(self._temp.name) / "o.xlsx"
        export_excel(self.db, path)
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True)
        try:
            self.assertEqual(wb["单位刷卡"]["D2"].value, 90)
        finally:
            wb.close()

    def test_stats_split_uses_line_charge(self):
        rid = self.db.create_record(
            "2026-11-13", "单位刷卡", "单位", "戊",
            [line("lab", 11300, 2600, package=True)],
            operator="李刻勤", charge_cents=8000, package_name="健康证")
        self.db.append_record_items(
            rid, new_items=[line("ecg", 2500, 300, charge=2000)],
            actor={"id": 1, "name": "李刻勤", "is_admin": True})
        data = self.db.stats_charge_overview()
        # 实收只在整单层：套餐 80 + 加项实收 20 = 100；项目层不再摊实收
        self.assertEqual(data["totals"]["charge_cents"], 10000)


class EntryChargeSpinTests(unittest.TestCase):
    """登记页的「实收」输入框：默认跟单价，改过就不再跟。"""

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
        self._patches = [
            mock.patch.object(QMessageBox, "information", return_value=QMessageBox.Ok),
            mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok),
            mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No),
        ]
        for patch in self._patches:
            patch.start()
        self.win = MainWindow(self.db, self.user)

    def tearDown(self):
        for patch in self._patches:
            patch.stop()
        for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
            timer = getattr(self.win, attr, None)
            if timer is not None:
                timer.stop()
        self.win.close()
        self._temp.cleanup()

    def test_default_follows_price_and_quantity(self):
        self.win.item_combo.setCurrentIndex(self.win.item_combo.findData("lab"))
        self.assertAlmostEqual(self.win.charge_spin.value(), 113.0, places=2)
        self.win.quantity_spin.setValue(2)
        self.assertAlmostEqual(self.win.charge_spin.value(), 226.0, places=2)

    def test_manual_value_sticks(self):
        self.win.item_combo.setCurrentIndex(self.win.item_combo.findData("lab"))
        self.win.charge_spin.setValue(100)
        self.win.quantity_spin.setValue(3)          # 数量变了也不该覆盖手填的实收
        self.assertAlmostEqual(self.win.charge_spin.value(), 100.0, places=2)

    def test_saved_amount_uses_discounted_charge(self):
        self.win.name_edit.setText("甲")
        self.win.item_combo.setCurrentIndex(self.win.item_combo.findData("lab"))
        self.win.charge_spin.setValue(100)
        self.win.final_spin.setValue(26)
        self.win.add_entry_line()
        self.assertEqual(self.win.entry_charge_total_cents(), 10000)
        self.win.manual_save_record()
        self.assertEqual(self.db.list_records()[0]["real_cents"], 10000)

    def test_table_shows_package_and_amount(self):
        self.db.save_package("健康证", [{"code": "lab", "quantity": 1}], charge_cents=8000)
        package_id = self.db.get_packages()[0]["id"]
        self.win.name_edit.setText("乙")
        self.win._refresh_entry_packages()
        self.win.package_combo.setCurrentIndex(self.win.package_combo.findData(package_id))
        self.win.apply_package()
        self.win.item_combo.setCurrentIndex(self.win.item_combo.findData("ecg"))
        self.win.charge_spin.setValue(20)
        self.win.final_spin.setValue(3)
        self.win.add_entry_line()

        texts = [self.win.entry_table.item(r, 3).text()
                 for r in range(self.win.entry_table.rowCount())]
        self.assertEqual(texts, ["套餐内", "¥20.00"])
        self.assertEqual(self.win.entry_charge_total_cents(), 10000)


if __name__ == "__main__":
    unittest.main()
