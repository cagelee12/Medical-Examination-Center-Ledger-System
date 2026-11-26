# -*- coding: utf-8 -*-
"""2026-11-15 复核报告（v1.16.1）的五个问题，逐条回归。

报告的核心批评是"代码本身干净，问题都在测试没断言到的地方"。所以这里每条都
直接钉住那个出错的判断，而不是只验证外围表现：

P2-2  update_record 漏传 charge_cents 把套餐价清成 NULL（错钱）
P1-D  界面判重少了"行实收"，同项目同价不同实收的两行加不进去
P2-1  统计页「笔数」按明细行累加，同一项目多行被算成多笔
P2-4  mark_saved 回填 id 的匹配键不含实收，两行 id 可能互换
P2-3  行实收填过之后改不回"按单价 × 数量"
"""

import os
import tempfile
import unittest
from pathlib import Path

from ledger.database import Database, line_charge_key
from ledger.entry_draft import EntryDraft

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def line(code="chest", price=2600, final=1000, charge=None, quantity=1):
    data = {"code": code, "quantity": quantity, "unit_price_cents": price,
            "final_amount_cents": final}
    if charge is not None:
        data["charge_cents"] = charge
    return data


class Base(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "t.db")

    def tearDown(self):
        self._temp.cleanup()

    def _record(self, rid=None):
        return self.db.get_record(rid) if rid else self.db.list_records()[0]


class UpdateRecordKeepsPackagePriceTests(Base):
    """P2-2：不传 charge_cents 不能把套餐价冲掉。"""

    def setUp(self):
        super().setUp()
        self.rid = self.db.create_record(
            "2026-11-15", "单位刷卡", "", "张三",
            [line("chest", 4700, 800), line("lab", 11300, 2600)],
            operator="李刻勤", charge_cents=8000, package_name="健康证")

    def _items(self):
        return [dict(x, code=x["item_code"]) for x in self._record(self.rid)["items"]]

    def test_omitted_charge_keeps_package_price(self):
        """只改姓名、不传 charge_cents / package_name：打包价必须原样保留。

        以前这两个参数默认 None / ""，SQL 又是无条件覆盖 → 一单 80 元的套餐账
        被改回按明细合计 154 元，不报错不提示。
        """
        self.db.update_record(self.rid, "2026-11-15", "单位刷卡", "", "张三改",
                              self._items(), operator="李刻勤", deleted_ids=[])
        record = self._record(self.rid)
        self.assertEqual(record["charge_cents"], 8000, "套餐价不能被清空")
        self.assertEqual(record["package_name"], "健康证")
        self.assertEqual(self.db.list_records()[0]["real_cents"], 8000)

    def test_explicit_none_still_clears(self):
        """明确传 None = 取消套餐价（界面的「取消套餐」走这条）。"""
        self.db.update_record(self.rid, "2026-11-15", "单位刷卡", "", "张三改",
                              self._items(), operator="李刻勤", deleted_ids=[],
                              charge_cents=None, package_name="")
        record = self._record(self.rid)
        self.assertIsNone(record["charge_cents"])
        self.assertEqual(record["package_name"], "")
        self.assertEqual(self.db.list_records()[0]["real_cents"], 16000)

    def test_new_value_is_written(self):
        self.db.update_record(self.rid, "2026-11-15", "单位刷卡", "", "张三改",
                              self._items(), operator="李刻勤", deleted_ids=[],
                              charge_cents=9900)
        self.assertEqual(self._record(self.rid)["charge_cents"], 9900)


class LineChargeIdentityTests(Base):
    """P1-D：判定"两行是否重复"必须含行实收，且全系统只有一处口径。"""

    def test_charge_key_normalizes_none(self):
        self.assertEqual(line_charge_key({"unit_price_cents": 2600, "quantity": 2}), 5200)
        self.assertEqual(line_charge_key({"unit_price_cents": 2600, "quantity": 2,
                                          "charge_cents": 5200}), 5200)

    def test_same_line_distinguishes_charge(self):
        a = line("doppler", 2600, 1000, charge=1000)
        b = line("doppler", 2600, 1000, charge=2000)
        self.assertFalse(EntryDraft.same_line(a, b), "只有实收不同也是两笔")
        self.assertTrue(EntryDraft.same_line(a, dict(a)))

    def test_draft_accepts_two_rows_with_different_charge(self):
        draft = EntryDraft()
        self.assertTrue(draft.add(line("doppler", 2600, 1000, charge=1000)))
        self.assertTrue(draft.add(line("doppler", 2600, 1000, charge=2000)))
        self.assertFalse(draft.add(line("doppler", 2600, 1000, charge=1000)),
                         "完全相同的第三行仍要拦")
        self.assertEqual(len(draft.lines), 2)

    def test_database_accepts_two_rows_with_different_charge(self):
        rid = self.db.create_record(
            "2026-11-15", "单位刷卡", "单位", "甲",
            [line("doppler", 2600, 1000, charge=1000),
             line("doppler", 2600, 1000, charge=2000)], operator="李刻勤")
        self.assertEqual(len(self._record(rid)["items"]), 2)
        self.assertEqual(self.db.list_records()[0]["real_cents"], 3000)

    def test_database_still_blocks_exact_duplicate(self):
        with self.assertRaises(ValueError):
            self.db.create_record(
                "2026-11-15", "单位刷卡", "单位", "甲",
                [line("doppler", 2600, 1000, charge=1000),
                 line("doppler", 2600, 1000, charge=1000)], operator="李刻勤")

    def test_interface_has_no_second_judgement(self):
        """界面不许再有自己的判重实现（口径只有一处）。"""
        from ledger.main_window import MainWindow
        self.assertFalse(hasattr(MainWindow, "_same_line"),
                         "MainWindow._same_line 已删除，统一用 EntryDraft.same_line")


class AppendSameBatchDuplicateTests(Base):
    """N2：同一次保存里"改一行 + 追加一行"，追加的与改后一致时必须拦住。

    以前 `append_record_items` 更新完只把 `item_code` 回写进 existing 快照，
    新行判重拿的是旧的数量/单价/折后/实收，于是同一批里能造出两条一模一样的明细。
    """

    actor = {"id": 1, "name": "李刻勤", "is_admin": True}

    def _one_line_record(self, name, charge=1000):
        rid = self.db.create_record("2026-11-16", "单位刷卡", "单位", name,
                                    [line("chest", 4700, 800, charge=charge)],
                                    operator="李刻勤")
        return rid, self._record(rid)["items"][0]

    def test_change_charge_then_append_same_charge_is_blocked(self):
        rid, item = self._one_line_record("甲")
        with self.assertRaises(ValueError):
            self.db.append_record_items(
                rid,
                updated_items=[{"id": item["id"], "code": "chest", "quantity": 1,
                                "unit_price_cents": 4700, "final_amount_cents": 800,
                                "charge_cents": 2000}],
                new_items=[line("chest", 4700, 800, charge=2000)],
                actor=self.actor)
        self.assertEqual(len(self._record(rid)["items"]), 1, "被拦后不能留下多出来的行")

    def test_change_quantity_then_append_same_quantity_is_blocked(self):
        rid, item = self._one_line_record("乙")
        with self.assertRaises(ValueError):
            self.db.append_record_items(
                rid,
                updated_items=[{"id": item["id"], "code": "chest", "quantity": 2,
                                "unit_price_cents": 4700, "final_amount_cents": 800,
                                "charge_cents": 1000}],
                new_items=[line("chest", 4700, 800, charge=1000, quantity=2)],
                actor=self.actor)

    def test_different_charge_still_allowed(self):
        """正常追加不同实收的行不能被误伤。"""
        rid, _item = self._one_line_record("丙")
        self.db.append_record_items(rid, new_items=[line("chest", 4700, 800, charge=3000)],
                                    actor=self.actor)
        self.assertEqual(len(self._record(rid)["items"]), 2)


class StatsRecordCountTests(Base):
    """P2-1：项目表「笔数」是台账条数，不是明细行数。"""

    def test_same_item_twice_in_one_record_counts_once(self):
        self.db.create_record("2026-11-15", "单位刷卡", "A", "甲",
                              [line("ultrasound", 35100, 9000),
                               line("ultrasound", 28000, 7000)], operator="李刻勤")
        data = self.db.stats_charge_overview()
        item = next(x for x in data["items"] if x["item_code"] == "ultrasound")
        self.assertEqual(item["record_count"], 1, "同一条台账里两行只算 1 笔")
        self.assertEqual(item["total_quantity"], 2, "数量仍然按行累加")

    def test_three_records_same_item(self):
        for i in range(3):
            self.db.create_record(f"2026-11-{15 + i}", "单位刷卡", "A", f"人{i}",
                                  [line("ultrasound", 35100, 9000)], operator="李刻勤")
        data = self.db.stats_charge_overview()
        item = next(x for x in data["items"] if x["item_code"] == "ultrasound")
        self.assertEqual(item["record_count"], 3)
        self.assertEqual(data["totals"]["record_count"], 3)

    def test_item_count_never_exceeds_records_for_single_item_books(self):
        """每单只有一个项目时，项目笔数合计必须等于台账笔数。"""
        for i in range(4):
            self.db.create_record(f"2026-11-{15 + i}", "钱条", "B", f"人{i}",
                                  [line("chest", 4700, 800)], operator="李刻勤")
        data = self.db.stats_charge_overview()
        self.assertEqual(sum(x["record_count"] for x in data["items"]),
                         data["totals"]["record_count"])


class MarkSavedIdentityTests(unittest.TestCase):
    """P2-4：回填 id 的键含实收，库里顺序与界面不同也不会错配。"""

    def test_ids_follow_charge_not_position(self):
        draft = EntryDraft()
        draft.lines = [line("doppler", 2600, 1000, charge=1000),
                       line("doppler", 2600, 1000, charge=2000)]
        for row in draft.lines:
            row["id"] = None
        server = [
            {"id": 101, "item_code": "doppler", "quantity": 1, "unit_price_cents": 2600,
             "final_amount_cents": 1000, "charge_cents": 2000, "created_by": "甲"},
            {"id": 102, "item_code": "doppler", "quantity": 1, "unit_price_cents": 2600,
             "final_amount_cents": 1000, "charge_cents": 1000, "created_by": "乙"},
        ]
        draft.mark_saved(server)
        self.assertEqual([x["id"] for x in draft.lines], [102, 101],
                         "实收 1000 的那行必须拿到 102")
        self.assertEqual([x["created_by"] for x in draft.lines], ["乙", "甲"])


class RowChargeCanBeClearedTests(Base):
    """P2-3：行实收能改回"按单价 × 数量"（NULL），也能保持、能改值。"""

    def setUp(self):
        super().setUp()
        self.rid = self.db.create_record(
            "2026-11-15", "单位刷卡", "单位", "丙",
            [line("chest", 4700, 800, charge=2000)], operator="李刻勤")
        item = self._record(self.rid)["items"][0]
        self.base = {"id": item["id"], "code": "chest", "quantity": 1,
                     "unit_price_cents": 4700, "final_amount_cents": 800}
        self.actor = {"id": 1, "name": "李刻勤", "is_admin": True}

    def _row(self):
        return self._record(self.rid)["items"][0]

    def test_explicit_none_clears_to_price(self):
        self.db.append_record_items(self.rid,
                                    updated_items=[{**self.base, "charge_cents": None}],
                                    actor=self.actor)
        self.assertIsNone(self._row()["charge_cents"])
        self.assertEqual(self.db.list_records()[0]["real_cents"], 4700)

    def test_omitted_keeps_current_value(self):
        self.db.append_record_items(self.rid, updated_items=[dict(self.base)],
                                    actor=self.actor)
        self.assertEqual(self._row()["charge_cents"], 2000)

    def test_new_value_is_written(self):
        self.db.append_record_items(self.rid,
                                    updated_items=[{**self.base, "charge_cents": 3000}],
                                    actor=self.actor)
        self.assertEqual(self._row()["charge_cents"], 3000)

    def test_update_record_incremental_also_clears(self):
        self.db.update_record(self.rid, "2026-11-15", "单位刷卡", "单位", "丙",
                              [{**self.base, "charge_cents": None}],
                              operator="李刻勤", deleted_ids=[])
        self.assertIsNone(self._row()["charge_cents"])


if __name__ == "__main__":
    unittest.main()
