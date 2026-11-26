# -*- coding: utf-8 -*-
"""v1.12 金额模型：折后金额人工填写 + 套餐实收金额。

两条业务事实决定了这里的断言：
1. 折后是给检查科室的诊断费/返款，每个人的折扣比例不同，软件算不出来，
   所以它由人直接填，不再等于「每份返款 × 数量」。
2. 套餐可以设打包实收金额（如健康证 80 元），导出「金额」列就写它；
   它与各项单价合计不相等是允许的——手工台账里本来就常常对不上。
"""
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from ledger.database import Database
from ledger.exporter import export_excel
from ledger.importer import import_workbook

ITEM = "chest"  # 胸片：模板里既有原价列也有折后列


class FinalAmountTests(unittest.TestCase):
    """折后金额是手填值，不做任何派生。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "final.db")

    def tearDown(self):
        self._temp.cleanup()

    def test_final_is_taken_as_typed(self):
        """3 份共 100 元：入库就是 100 元，不被拆成 33.33×3。"""
        record_id = self.db.create_record(
            "2026-11-09", "单位刷卡", "测试单位", "张三",
            [{"code": ITEM, "quantity": 3, "unit_price_cents": 8000,
              "final_amount_cents": 10000}], operator="李刻勤")
        record = self.db.get_record(record_id)
        self.assertEqual(record["items"][0]["final_amount_cents"], 10000)
        self.assertEqual(record["items"][0]["refund_cents"], 0)
        self.assertEqual(record["total_cents"], 10000)

    def test_legacy_refund_still_multiplies(self):
        """旧调用只给每份返款时，仍按「× 数量」换算，老数据不至于变成 0。"""
        record_id = self.db.create_record(
            "2026-11-09", "单位刷卡", "测试单位", "李四",
            [{"code": ITEM, "quantity": 2, "unit_price_cents": 8000,
              "refund_cents": 3000}], operator="李刻勤")
        record = self.db.get_record(record_id)
        self.assertEqual(record["items"][0]["final_amount_cents"], 6000)
        self.assertEqual(record["total_cents"], 6000)

    def test_final_above_price_is_allowed(self):
        """折后可以大于「原价」：每人折扣比例不同，软件不替人判断。

        但 v1.16 起还要求折后 ≤ **实收**（否则这单赔钱），
        所以这里把行实收填成 15000 —— 折后 12000 仍大于单价 8000，又不超实收。
        """
        record_id = self.db.create_record(
            "2026-11-09", "单位刷卡", "测试单位", "王五",
            [{"code": ITEM, "quantity": 1, "unit_price_cents": 8000,
              "charge_cents": 15000, "final_amount_cents": 12000}],
            operator="李刻勤")
        record = self.db.get_record(record_id)
        self.assertEqual(record["total_cents"], 12000)
        self.assertEqual(record["items"][0]["unit_price_cents"], 8000)

    def test_negative_final_is_rejected(self):
        with self.assertRaises(ValueError):
            self.db.create_record(
                "2026-11-09", "单位刷卡", "测试单位", "赵六",
                [{"code": ITEM, "quantity": 1, "unit_price_cents": 8000,
                  "final_amount_cents": -100}], operator="李刻勤")
        self.assertEqual(self.db.list_records(), [], "被拒绝的记录不能留下空壳")


class PackageChargeTests(unittest.TestCase):
    """套餐实收金额：存得下、带得出、导出写进「金额」列。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.db = Database(self.root / "charge.db")

    def tearDown(self):
        self._temp.cleanup()

    def test_charge_is_saved_and_read_back(self):
        package_id = self.db.save_package(
            "健康证", [{"code": ITEM, "quantity": 1, "unit_price_cents": 10000}],
            note="固定胸片", charge_cents=8000)
        package = self.db.get_package(package_id)
        self.assertEqual(package["charge_cents"], 8000)
        self.assertEqual(package["note"], "固定胸片")

    def test_charge_is_optional(self):
        package_id = self.db.save_package(
            "入职体检", [{"code": ITEM, "quantity": 1}])
        self.assertIsNone(self.db.get_package(package_id)["charge_cents"])

    def test_negative_charge_is_rejected(self):
        with self.assertRaises(ValueError):
            self.db.save_package("坏套餐", [{"code": ITEM}], charge_cents=-1)

    def test_export_amount_column_uses_charge(self):
        """导出 D 列写实收金额，即使各项单价合计是 100。"""
        self.db.create_record(
            "2026-11-09", "单位刷卡", "测试单位", "张三",
            [{"code": ITEM, "quantity": 1, "unit_price_cents": 10000,
              "final_amount_cents": 3000}], operator="李刻勤", charge_cents=8000)
        path = self.root / "charged.xlsx"
        export_excel(self.db, path)
        workbook = load_workbook(path, data_only=True)
        sheet = workbook["单位刷卡"]
        self.assertEqual(sheet["D2"].value, 80)
        workbook.close()

    def test_export_falls_back_to_price_sum(self):
        """没设实收金额时，D 列按单价 × 数量合计。"""
        self.db.create_record(
            "2026-11-09", "单位刷卡", "测试单位", "李四",
            [{"code": ITEM, "quantity": 2, "unit_price_cents": 5000,
              "final_amount_cents": 2500}], operator="李刻勤")
        path = self.root / "plain.xlsx"
        export_excel(self.db, path)
        workbook = load_workbook(path, data_only=True)
        self.assertEqual(workbook["单位刷卡"]["D2"].value, 100)
        workbook.close()

    def test_roundtrip_keeps_charge_and_final(self):
        """导出 → 导入 → 再导出：金额列与折后列都不漂移。"""
        self.db.create_record(
            "2026-11-09", "单位刷卡", "测试单位", "张三",
            [{"code": ITEM, "quantity": 1, "unit_price_cents": 10000,
              "final_amount_cents": 3000}], operator="李刻勤", charge_cents=8000)
        first = self.root / "first.xlsx"
        export_excel(self.db, first)

        other = Database(self.root / "again.db")
        reports, _skipped = import_workbook(other, first, operator="李刻勤")
        self.assertEqual(sum(r.rows_imported for r in reports), 1)

        record = other.get_records_with_items()[0]
        self.assertEqual(record["charge_cents"], 8000)
        self.assertEqual(record["items"][0]["final_amount_cents"], 3000)

        second = self.root / "second.xlsx"
        export_excel(other, second)
        before = load_workbook(first, data_only=True)["单位刷卡"]
        after = load_workbook(second, data_only=True)["单位刷卡"]
        self.assertEqual(before["D2"].value, after["D2"].value)
        # 折后列写的是这条明细的金额（3000 分 = 30 元）
        self.assertEqual(after["D2"].value, 80)


if __name__ == "__main__":
    unittest.main()
