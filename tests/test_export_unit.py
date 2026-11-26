# -*- coding: utf-8 -*-
"""导出 Excel 的「单位」列：单位为空时用套餐名顶上。

前台反馈：手工台账里「单位」这一栏填的就是套餐名（散客做健康证，单位栏写"健康证"），
但系统里单位可以留空、套餐单独存，导出后就变成空白一列，和手工台账对不上。

规则（与查询页显示口径一致）：
    有单位            → 写单位
    单位空 + 有套餐   → 写套餐名
    两者都有          → 写单位（套餐在项目列里能看出来）
    两者都空          → 空
"""

import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from ledger.database import Database
from ledger.exporter import export_excel


def line(code="chest", price=4700, final=800):
    return {"code": code, "quantity": 1, "unit_price_cents": price,
            "final_amount_cents": final}


class ExportUnitColumnTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.db = Database(self.root / "unit.db")

    def tearDown(self):
        self._temp.cleanup()

    def _units(self):
        path = self.root / "out.xlsx"
        export_excel(self.db, path)
        wb = load_workbook(path, data_only=True)
        try:
            ws = wb["单位刷卡"]
            return {ws.cell(r, 3).value: (ws.cell(r, 2).value or "")
                    for r in range(2, ws.max_row + 1)}
        finally:
            wb.close()

    def test_unit_empty_falls_back_to_package_name(self):
        self.db.create_record("2026-11-13", "单位刷卡", "", "甲", [line()],
                              operator="李刻勤", charge_cents=8000,
                              package_name="健康证（食品）")
        self.assertEqual(self._units()["甲"], "健康证（食品）")

    def test_unit_wins_when_both_present(self):
        self.db.create_record("2026-11-13", "单位刷卡", "甲公司", "乙", [line()],
                              operator="李刻勤", charge_cents=8000,
                              package_name="健康证（食品）")
        self.assertEqual(self._units()["乙"], "甲公司")

    def test_unit_only_unchanged(self):
        self.db.create_record("2026-11-13", "单位刷卡", "乙公司", "丙", [line()],
                              operator="李刻勤")
        self.assertEqual(self._units()["丙"], "乙公司")

    def test_both_empty_stays_empty(self):
        self.db.create_record("2026-11-13", "单位刷卡", "", "丁", [line()],
                              operator="李刻勤")
        self.assertEqual(self._units()["丁"], "")

    def test_amount_unaffected(self):
        """兜底只影响单位列，金额仍按整单实收。"""
        self.db.create_record("2026-11-13", "单位刷卡", "", "戊", [line()],
                              operator="李刻勤", charge_cents=8000,
                              package_name="健康证（食品）")
        path = self.root / "out.xlsx"
        export_excel(self.db, path)
        wb = load_workbook(path, data_only=True)
        try:
            ws = wb["单位刷卡"]
            self.assertEqual(ws.cell(2, 4).value, 80)
        finally:
            wb.close()


if __name__ == "__main__":
    unittest.main()
