# -*- coding: utf-8 -*-
"""2026-12-16 第二轮修复：历史同签名重复行不锁死保存、负单价冲销行可原样保存。"""

import tempfile
import unittest
from pathlib import Path

from ledger.database import Database


def base_line(code="chest", price=4700, final=4700):
    return {"code": code, "quantity": 1, "unit_price_cents": price,
            "final_amount_cents": final}


class LegacyDuplicateSignatureTests(unittest.TestCase):
    """库里已有同签名两行（导入器遗留）时仍能改字；再新增重复仍要拦。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "dup.db")
        self.rid = self.db.create_record(
            "2026-12-16", "禾连", "A", "重复行测试",
            [base_line("chest", 4700, 3000)], operator="乙")
        # 模拟导入器直接 INSERT 出的同签名第二行（跳过界面与数据层查重）
        with self.db.session() as conn:
            conn.execute(
                "INSERT INTO record_items(record_id, item_code, item_name, quantity, "
                "unit_price_cents, refund_cents, final_amount_cents, created_by, from_package, "
                "charge_cents) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (self.rid, "chest", "胸片", 1, 4700, 0, 3000, "导入", 0, None),
            )
        self.assertEqual(len(self.db.get_record(self.rid)["items"]), 2)

    def tearDown(self):
        self.temp.cleanup()

    def _items(self):
        return [dict(i, code=i["item_code"]) for i in self.db.get_record(self.rid)["items"]]

    def test_legacy_duplicate_rows_can_still_be_saved(self):
        self.db.update_record(self.rid, "2026-12-16", "禾连", "A", "重复行改名",
                              self._items(), operator="乙", deleted_ids=[])
        self.assertEqual(self.db.get_record(self.rid)["name"], "重复行改名")
        self.assertEqual(len(self.db.get_record(self.rid)["items"]), 2)

    def test_editing_one_of_legacy_duplicates_allowed(self):
        items = self._items()
        items[0]["quantity"] = 2
        self.db.update_record(self.rid, "2026-12-16", "禾连", "A", "重复行测试",
                              items, operator="乙", deleted_ids=[])
        qty = sorted(i["quantity"] for i in self.db.get_record(self.rid)["items"])
        self.assertEqual(qty, [1, 2])

    def test_adding_third_duplicate_still_blocked(self):
        items = self._items()
        items.append(base_line("chest", 4700, 3000))
        with self.assertRaises(ValueError):
            self.db.update_record(self.rid, "2026-12-16", "禾连", "A", "重复行测试",
                                  items, operator="乙", deleted_ids=[])

    def test_new_duplicate_on_normal_record_still_blocked(self):
        rid = self.db.create_record(
            "2026-12-16", "禾连", "A", "正常单",
            [base_line("lab", 11300, 8000)], operator="乙")
        items = [dict(i, code=i["item_code"]) for i in self.db.get_record(rid)["items"]]
        items.append(base_line("lab", 11300, 8000))
        with self.assertRaises(ValueError):
            self.db.update_record(rid, "2026-12-16", "禾连", "A", "正常单",
                                  items, operator="乙", deleted_ids=[])


class NegativeUnitPriceReversalTests(unittest.TestCase):
    """负单价冲销行（导入遗留）原样保存要放过；改出新负数仍拦。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "negprice.db")
        self.rid = self.db.create_record(
            "2026-12-16", "禾连", "A", "负单价冲销",
            [base_line("chest", 4700, 4700)], operator="乙")
        # 模拟导入器写入的负单价冲销账（单价与折后都是负）
        with self.db.session() as conn:
            conn.execute(
                "UPDATE record_items SET unit_price_cents=-4700, final_amount_cents=-4700 "
                "WHERE record_id=?", (self.rid,))

    def tearDown(self):
        self.temp.cleanup()

    def _items(self):
        return [dict(i, code=i["item_code"]) for i in self.db.get_record(self.rid)["items"]]

    def test_negative_unit_price_line_can_still_be_saved(self):
        self.db.update_record(self.rid, "2026-12-16", "禾连", "A", "改名",
                              self._items(), operator="乙", deleted_ids=[])
        self.assertEqual(self.db.get_record(self.rid)["name"], "改名")

    def test_new_negative_price_still_blocked(self):
        items = self._items()
        items[0]["unit_price_cents"] = -9000
        with self.assertRaises(ValueError):
            self.db.update_record(self.rid, "2026-12-16", "禾连", "A", "改名",
                                  items, operator="乙", deleted_ids=[])
