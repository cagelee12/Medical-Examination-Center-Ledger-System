# -*- coding: utf-8 -*-
"""EntryDraft 的单元测试：不启动界面，直接测状态维护。

这是"改一处漏四处"的正面防线——所有会破坏状态的操作，在这里逐条钉死。
界面层的集成测试见 `test_entry_state_invariants.py`。
"""
import unittest

from ledger.entry_draft import EntryDraft


def line(code, price, final, qty=1, package=False, line_id=None, owner=""):
    data = {"code": code, "quantity": qty, "unit_price_cents": price,
            "final_amount_cents": final, "created_by": owner}
    if package:
        data["from_package"] = True
    if line_id is not None:
        data["id"] = line_id
    return data


def record(record_id=7, items=(), charge=None, package_name="", owner="李刻勤"):
    return {
        "id": record_id, "record_date": "2026-11-13", "channel": "单位刷卡",
        "unit": "单位", "name": "甲", "charge_cents": charge,
        "package_name": package_name, "created_by": owner,
        "items": [
            {"id": 1, "item_code": "chest", "item_name": "胸片", "quantity": 1,
             "unit_price_cents": 4700, "final_amount_cents": 800,
             "created_by": owner, "from_package": 1},
            {"id": 2, "item_code": "lab", "item_name": "化验", "quantity": 1,
             "unit_price_cents": 11300, "final_amount_cents": 2600,
             "created_by": owner, "from_package": 0},
        ],
    }


class DraftStateTests(unittest.TestCase):
    def setUp(self):
        self.draft = EntryDraft()

    def test_reset_clears_everything(self):
        self.draft.load(record(charge=8000, package_name="健康证"))
        self.draft.remove(0)
        self.draft.reset()
        self.assertIsNone(self.draft.record_id)
        self.assertEqual(self.draft.lines, [])
        self.assertEqual(self.draft.deleted_ids, [])
        self.assertIsNone(self.draft.charge_cents)
        self.assertEqual(self.draft.package_name, "")
        self.assertTrue(self.draft.is_new_session)

    def test_load_keeps_ids_and_source_marks(self):
        self.draft.load(record(charge=8000, package_name="健康证"))
        self.assertEqual(self.draft.record_id, 7)
        self.assertFalse(self.draft.is_new_session)
        self.assertEqual(len(self.draft.lines), 2)
        self.assertEqual(self.draft.lines[0]["id"], 1)
        self.assertTrue(self.draft.lines[0]["from_package"])
        self.assertFalse(self.draft.lines[1]["from_package"])

    def test_add_strips_id(self):
        """新加的行永远不能带着别处的行 id。"""
        self.assertTrue(self.draft.add(line("chest", 4700, 800, line_id=99)))
        self.assertIsNone(self.draft.lines[0]["id"])

    def test_add_rejects_duplicate(self):
        self.draft.add(line("chest", 4700, 800))
        self.assertFalse(self.draft.add(line("chest", 4700, 800)))
        self.assertEqual(len(self.draft.lines), 1)

    def test_add_allows_same_item_different_price(self):
        self.draft.add(line("ultrasound", 35100, 9000))
        self.assertTrue(self.draft.add(line("ultrasound", 20000, 5000)))
        self.assertEqual(len(self.draft.lines), 2)

    def test_replace_keeps_id_and_package_mark(self):
        """「更新选中行」最容易丢的两样东西。"""
        self.draft.load(record())
        self.draft.replace(0, line("chest", 6000, 900))
        updated = self.draft.lines[0]
        self.assertEqual(updated["id"], 1, "行 id 必须保住，否则下次保存会多插一行")
        self.assertTrue(updated["from_package"], "来源标记必须保住，否则套餐行被重复计价")
        self.assertEqual(updated["unit_price_cents"], 6000)
        self.assertEqual(updated["created_by"], "李刻勤", "改内容不等于抢归属")

    def test_remove_tracks_only_saved_lines(self):
        self.draft.load(record())                     # 先有一条已入库的账
        self.draft.add(line("ecg", 2500, 300))       # 再加一行未入库的
        self.draft.remove(2)
        self.assertEqual(self.draft.deleted_ids, [], "没入库的行不该记入待删")

        self.draft.remove(0)                          # 库里那行
        self.assertEqual(self.draft.deleted_ids, [1])
        self.assertEqual(len(self.draft.lines), 1)

    def test_extend_pending_clears_id_and_package(self):
        """补录搬行：只带项目，不带行号和套餐标记。"""
        self.draft.load(record())
        added = self.draft.extend_pending([line("ecg", 2500, 300, package=True, line_id=55)])
        self.assertIsNone(added[0]["id"])
        self.assertNotIn("from_package", added[0])
        self.assertEqual(added[0]["code"], "ecg")

    def test_mark_saved_backfills_by_signature(self):
        self.draft.load(record())
        self.draft.add(line("ecg", 2500, 300))
        items = [
            {"id": 1, "item_code": "chest", "quantity": 1,
             "unit_price_cents": 4700, "final_amount_cents": 800, "created_by": "李刻勤"},
            {"id": 2, "item_code": "lab", "quantity": 1,
             "unit_price_cents": 11300, "final_amount_cents": 2600, "created_by": "李刻勤"},
            {"id": 3, "item_code": "ecg", "quantity": 1,
             "unit_price_cents": 2500, "final_amount_cents": 300, "created_by": "李刻勤"},
        ]
        self.draft.deleted_ids = [99]
        self.draft.mark_saved(items)
        self.assertEqual(self.draft.lines[2]["id"], 3)
        self.assertEqual(self.draft.deleted_ids, [], "保存后待删列表必须清空")

    def test_totals_use_single_source(self):
        self.draft.load(record(charge=8000))
        # 胸片在套餐内（分摊打包价），化验是套餐外 113
        self.assertEqual(self.draft.total_charge(), 8000 + 11300)
        self.assertEqual(self.draft.total_final(), 800 + 2600)
        self.assertEqual(self.draft.total_gross(), 4700 + 11300)

    def test_problems_reports_foreign_id(self):
        """自检能主动发现"行 id 不属于当前记录"。"""
        class FakeDB:
            def get_record(self, _rid):
                return {"items": [{"id": 1}, {"id": 2}]}

        self.draft.load(record())
        # 绕过 add 直接塞一行带外来 id 的（模拟历史脏数据/别人直接改列表）
        self.draft.lines.append(line("ecg", 2500, 300, line_id=999))
        db = FakeDB()
        self.assertIn("不属于记录", "；".join(self.draft.problems(db)))


if __name__ == "__main__":
    unittest.main()
