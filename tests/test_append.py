"""方案 B：追加权下放 + 同客户查重弹窗。

规则：
- 任何人都可以往他人录入的台账里**新增**项目行；
- 只能修改/删除**自己录入**的明细行；
- 已有项目不允许重复追加（避免同一项目出现两行）；
- 新建台账时命中同日期+同单位+同姓名 → 弹窗选择补录/另开/取消。
"""
import os
import tempfile
import unittest
from pathlib import Path

# 必须在创建 QApplication 之前设置：本模块在 discover 里按字母序最先导入，
# 一旦它以默认平台建了 QApplication，后面所有模块的 setdefault 都来不及，
# 整套测试就会跑在真实窗口平台上（弹窗会阻塞、窗口会闪现）。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from ledger.database import Database
from ledger.main_window import DuplicateCustomerDialog, MainWindow

app = QApplication.instance() or QApplication([])


class AppendPermissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "test.db")
        self.zhangsan = {"id": 1, "name": "张三", "is_admin": False}
        self.lisi = {"id": 2, "name": "李四", "is_admin": False}
        self.admin = {"id": 3, "name": "王管理", "is_admin": True}
        self.record_id = self.db.create_record(
            "2026-11-02", "单位刷卡", "示例公司", "客户甲",
            [{"code": "doppler", "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3000}],
            operator="张三",
        )

    def tearDown(self):
        self.temp.cleanup()

    def lines(self):
        return self.db.get_record(self.record_id)["items"]

    def test_original_lines_have_creator(self):
        self.assertEqual(self.lines()[0]["created_by"], "张三")

    def test_other_user_can_append_new_item(self):
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "mri", "quantity": 1, "unit_price_cents": 0, "refund_cents": 0}],
            actor=self.lisi,
        )
        items = self.lines()
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["created_by"], "张三")
        self.assertEqual(items[1]["created_by"], "李四")
        # 原行原样保留
        self.assertEqual(items[0]["item_code"], "doppler")
        self.assertEqual(items[0]["unit_price_cents"], 10000)
        # 合计与最后修改人更新
        record = self.db.get_record(self.record_id)
        self.assertEqual(record["total_cents"], 3000)
        self.assertEqual(record["updated_by"], "李四")
        self.assertEqual(record["created_by"], "张三")

    def test_duplicate_item_append_rejected(self):
        """完全相同的行（项目+数量+单价+返款）才拒，避免同一条流水记两遍。"""
        with self.assertRaises(ValueError):
            self.db.append_record_items(
                self.record_id,
                new_items=[{"code": "doppler", "quantity": 1, "unit_price_cents": 10000,
                            "refund_cents": 3000}],
                actor=self.lisi,
            )
        self.assertEqual(len(self.lines()), 1)

    def test_same_item_different_quantity_is_allowed(self):
        """同一项目、不同数量/价格是合法的多行（彩超按部位、化验价格不同）。"""
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "doppler", "quantity": 2, "unit_price_cents": 10000,
                        "refund_cents": 3000}],
            actor=self.lisi,
        )
        items = self.lines()
        self.assertEqual(len(items), 2)
        self.assertEqual([x["quantity"] for x in items], [1, 2])

    def test_cannot_modify_others_line(self):
        line_id = self.lines()[0]["id"]
        with self.assertRaises(PermissionError):
            self.db.append_record_items(
                self.record_id,
                updated_items=[{"id": line_id, "code": "doppler", "quantity": 9,
                                "unit_price_cents": 10000, "refund_cents": 3000}],
                actor=self.lisi,
            )
        self.assertEqual(self.lines()[0]["quantity"], 1)

    def test_cannot_delete_others_line(self):
        line_id = self.lines()[0]["id"]
        with self.assertRaises(PermissionError):
            self.db.append_record_items(self.record_id, deleted_ids=[line_id], actor=self.lisi)
        self.assertEqual(len(self.lines()), 1)

    def test_can_edit_and_delete_own_appended_line(self):
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "bone", "quantity": 2, "unit_price_cents": 5000, "refund_cents": 1000}],
            actor=self.lisi,
        )
        line_id = [x for x in self.lines() if x["item_code"] == "bone"][0]["id"]
        self.db.append_record_items(
            self.record_id,
            updated_items=[{"id": line_id, "code": "bone", "quantity": 3,
                            "unit_price_cents": 5000, "refund_cents": 1000}],
            actor=self.lisi,
        )
        self.assertEqual([x for x in self.lines() if x["item_code"] == "bone"][0]["quantity"], 3)
        self.db.append_record_items(self.record_id, deleted_ids=[line_id], actor=self.lisi)
        self.assertEqual([x["item_code"] for x in self.lines()], ["doppler"])

    def test_admin_can_still_modify_others_line(self):
        line_id = self.lines()[0]["id"]
        self.db.append_record_items(
            self.record_id,
            updated_items=[{"id": line_id, "code": "doppler", "quantity": 4,
                            "unit_price_cents": 10000, "refund_cents": 3000}],
            actor=self.admin,
        )
        self.assertEqual(self.lines()[0]["quantity"], 4)

    def test_append_keeps_record_untouched_via_update_record(self):
        """追加权不等于整条记录的修改权：update_record 仍然拒绝他人。"""
        with self.assertRaises(PermissionError):
            self.db.update_record(
                self.record_id, "2026-11-02", "单位刷卡", "示例公司", "客户甲",
                [{"code": "doppler", "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3000}],
                operator="李四", actor=self.lisi,
            )

    def test_full_edit_preserves_line_owner(self):
        """记录所有者整条修改时，他人追加的行仍归他人名下。"""
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "mri", "quantity": 1, "unit_price_cents": 0, "refund_cents": 0}],
            actor=self.lisi,
        )
        win = MainWindow(self.db, self.zhangsan)
        win._open_record(self.record_id)
        before = [dict(x) for x in win.entry_lines]
        win.entry_lines[1]["quantity"] = 2
        win._save_record_now()
        items = self.db.get_record(self.record_id)["items"]
        self.assertEqual(items[0]["created_by"], "张三")
        self.assertEqual(items[1]["created_by"], "李四")
        self.assertEqual(items[1]["quantity"], 2)
        self.assertEqual(before[1]["code"], "mri")

    def test_statistics_include_appended_lines(self):
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "mri", "quantity": 1, "unit_price_cents": 80000, "refund_cents": 20000}],
            actor=self.lisi,
        )
        rows = {row["item_name"]: row for row in
                self.db.stats_by_item("2026-01-01", "2026-12-31", "")}
        self.assertEqual(rows["核磁"]["total_refund_cents"], 20000)
        totals = self.db.stats_totals("2026-01-01", "2026-12-31", "")
        self.assertEqual(totals["total_refund_cents"], 23000)


class DuplicatePromptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "test.db")
        self.record_id = self.db.create_record(
            "2026-11-02", "单位刷卡", "示例公司", "客户甲",
            [{"code": "doppler", "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3000}],
            operator="张三",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_find_similar(self):
        found = self.db.find_similar_records("2026-11-02", "示例公司", "客户甲")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["id"], self.record_id)
        self.assertEqual(found[0]["item_count"], 1)
        self.assertIn("多普勒", found[0]["item_summary"])
        # 不同日期/不同姓名/不同单位都不命中
        self.assertEqual(self.db.find_similar_records("2026-11-03", "示例公司", "客户甲"), [])
        self.assertEqual(self.db.find_similar_records("2026-11-02", "示例公司", "客户乙"), [])
        self.assertEqual(self.db.find_similar_records("2026-11-02", "别的公司", "客户甲"), [])
        # 前后空格归一化
        self.assertEqual(len(self.db.find_similar_records("2026-11-02", " 示例公司 ", "客户甲")), 1)

    def test_dialog_defaults(self):
        matches = self.db.find_similar_records("2026-11-02", "示例公司", "客户甲")
        dialog = DuplicateCustomerDialog(matches)
        self.assertEqual(dialog.target_id, self.record_id)
        self.assertEqual(dialog.choice, "cancel")

    def test_foreign_appended_counts(self):
        self.assertEqual(self.db.foreign_appended_counts(), {})
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "mri", "quantity": 1, "unit_price_cents": 0, "refund_cents": 0}],
            actor={"id": 2, "name": "李四", "is_admin": False},
        )
        self.assertEqual(self.db.foreign_appended_counts(), {self.record_id: 1})


class AppendUiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "test.db")
        self.record_id = self.db.create_record(
            "2026-11-02", "单位刷卡", "示例公司", "客户甲",
            [{"code": "doppler", "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3000}],
            operator="张三",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_others_record_opens_in_append_mode(self):
        win = MainWindow(self.db, {"id": 2, "name": "李四", "is_admin": False})
        win._open_record(self.record_id)
        self.assertTrue(win.entry_locked)
        self.assertTrue(win.entry_can_append)
        # 日期/类型/姓名锁定，但项目区可用
        self.assertFalse(win.date_edit.isEnabled())
        self.assertTrue(win.name_edit.isReadOnly())
        self.assertTrue(win.unit_edit.isReadOnly())
        self.assertTrue(win.item_combo.isEnabled())
        self.assertTrue(win.add_line_button.isEnabled())
        self.assertTrue(win.save_entry_button.isEnabled())
        self.assertFalse(win.update_line_button.isEnabled())
        self.assertFalse(win.remove_line_button.isEnabled())
        # 已有行不可改，新行可改
        self.assertFalse(win._line_editable(0))
        win.item_combo.setCurrentIndex(win.item_combo.findData("mri"))
        win.add_entry_line()
        self.assertEqual(len(win.entry_lines), 2)
        self.assertTrue(win._line_editable(1))

    def test_append_flow_saves_only_new_lines(self):
        win = MainWindow(self.db, {"id": 2, "name": "李四", "is_admin": False})
        win._open_record(self.record_id)
        win.item_combo.setCurrentIndex(win.item_combo.findData("mri"))
        win.add_entry_line()
        self.assertTrue(win._save_record_now())
        items = self.db.get_record(self.record_id)["items"]
        self.assertEqual([x["item_code"] for x in items], ["doppler", "mri"])
        self.assertEqual([x["created_by"] for x in items], ["张三", "李四"])
        self.assertEqual(items[0]["unit_price_cents"], 10000)  # 原行未被改写

    def test_owner_record_is_full_edit(self):
        win = MainWindow(self.db, {"id": 1, "name": "张三", "is_admin": False})
        win._open_record(self.record_id)
        self.assertFalse(win.entry_locked)
        self.assertTrue(win.update_line_button.isEnabled())
        self.assertTrue(win._line_editable(0))


if __name__ == "__main__":
    unittest.main()
