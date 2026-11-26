"""权限控制测试：普通账户只能改自己录入的台账，管理员可改全部。"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from ledger.database import Database
from ledger.main_window import MainWindow

ITEMS = [{"code": "doppler", "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3000}]


class PermissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _db_with_users(self, path):
        db = Database(path)
        db.create_user("张三", "1234", is_admin=False)
        db.create_user("李四", "1234", is_admin=False)
        db.create_user("王管理", "1234", is_admin=True)
        return db

    def test_owner_can_edit_and_delete(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._db_with_users(Path(temp) / "p.db")
            rid = db.create_record("2026-11-01", "单位刷卡", "单位", "客户甲", ITEMS, operator="张三")
            zhang = {"id": 1, "name": "张三", "is_admin": False}

            self.assertEqual(db.can_edit_record(rid, zhang), (True, ""))
            db.update_record(rid, "2026-11-01", "单位刷卡", "单位", "客户甲改", ITEMS,
                             operator="张三", actor=zhang)
            self.assertEqual(db.get_record(rid)["name"], "客户甲改")
            db.delete_record(rid, actor=zhang)
            self.assertEqual(db.list_records(), [])

    def test_other_user_blocked(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._db_with_users(Path(temp) / "p.db")
            rid = db.create_record("2026-11-01", "单位刷卡", "单位", "客户甲", ITEMS, operator="张三")
            li = {"id": 2, "name": "李四", "is_admin": False}

            allowed, reason = db.can_edit_record(rid, li)
            self.assertFalse(allowed)
            self.assertIn("张三", reason)

            with self.assertRaises(PermissionError):
                db.update_record(rid, "2026-11-01", "单位刷卡", "单位", "被改坏了", ITEMS,
                                 operator="李四", actor=li)
            with self.assertRaises(PermissionError):
                db.delete_record(rid, actor=li)
            # 数据未被改动
            self.assertEqual(db.get_record(rid)["name"], "客户甲")

    def test_admin_can_edit_anyones_record(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._db_with_users(Path(temp) / "p.db")
            rid = db.create_record("2026-11-01", "单位刷卡", "单位", "客户甲", ITEMS, operator="张三")
            admin = {"id": 3, "name": "王管理", "is_admin": True}

            self.assertEqual(db.can_edit_record(rid, admin), (True, ""))
            db.update_record(rid, "2026-11-01", "单位刷卡", "单位", "管理员修正", ITEMS,
                             operator="王管理", actor=admin)
            self.assertEqual(db.get_record(rid)["name"], "管理员修正")
            # 原作者保留，修改人更新
            self.assertEqual(db.get_record(rid)["created_by"], "张三")
            self.assertEqual(db.get_record(rid)["updated_by"], "王管理")
            db.delete_record(rid, actor=admin)
            self.assertEqual(db.list_records(), [])

    def test_legacy_record_without_owner_is_editable(self):
        """历史/导入数据没有创建人时不锁定，避免历史台账无法维护。"""
        with tempfile.TemporaryDirectory() as temp:
            db = self._db_with_users(Path(temp) / "p.db")
            rid = db.create_record("2026-08-01", "钱条", "单位", "历史客户", ITEMS, operator="")
            li = {"id": 2, "name": "李四", "is_admin": False}
            self.assertEqual(db.can_edit_record(rid, li), (True, ""))
            db.update_record(rid, "2026-08-01", "钱条", "单位", "历史客户改", ITEMS,
                             operator="李四", actor=li)
            self.assertEqual(db.get_record(rid)["name"], "历史客户改")

    def test_no_actor_means_no_check(self):
        """不传 actor（导入、迁移、老测试）时行为与之前一致。"""
        with tempfile.TemporaryDirectory() as temp:
            db = self._db_with_users(Path(temp) / "p.db")
            rid = db.create_record("2026-11-01", "单位刷卡", "单位", "客户甲", ITEMS, operator="张三")
            db.update_record(rid, "2026-11-01", "单位刷卡", "单位", "直接改", ITEMS, operator="")
            self.assertEqual(db.get_record(rid)["name"], "直接改")
            db.delete_record(rid)

    def test_ui_locks_others_record_but_allows_append(self):
        """方案 B：他人记录改为"追加模式"——已有内容锁死，但可以新增项目行。"""
        with tempfile.TemporaryDirectory() as temp:
            db = self._db_with_users(Path(temp) / "p.db")
            rid = db.create_record("2026-11-01", "单位刷卡", "单位", "客户甲", ITEMS, operator="张三")

            li = {"id": 2, "name": "李四", "is_admin": False}
            admin = {"id": 3, "name": "王管理", "is_admin": True}

            window = MainWindow(db, li)
            window.query_table.selectRow(0)
            window.edit_selected_record()
            self.assertTrue(window.entry_locked)
            self.assertTrue(window.entry_can_append)
            self.assertTrue(window.name_edit.isReadOnly())
            self.assertFalse(window.update_line_button.isEnabled())
            self.assertFalse(window.remove_line_button.isEnabled())
            # 姓名/日期等基础字段改不动
            window.name_edit.setText("偷偷改")
            self.assertFalse(window.entry_dirty)
            window._save_record_now()  # 追加模式下没有待写内容，不会改动任何数据
            self.assertEqual(db.get_record(rid)["name"], "客户甲")
            # 但追加新项目是允许的，且不会动到原有行
            self.assertTrue(window.add_line_button.isEnabled())
            self.assertFalse(window._line_editable(0))
            window.item_combo.setCurrentIndex(window.item_combo.findData("mri"))
            window.add_entry_line()
            self.assertTrue(window._save_record_now())
            codes = [x["item_code"] for x in db.get_record(rid)["items"]]
            self.assertIn("mri", codes)
            self.assertIn("doppler", codes)

            # 切换为管理员后恢复完整编辑
            window.current_user = admin
            allowed, _reason = window._entry_permission(rid)
            self.assertTrue(allowed)
            window._set_entry_locked(False)
            self.assertTrue(window.save_entry_button.isEnabled())
            self.assertTrue(window.update_line_button.isEnabled())
            window.close()

    def test_query_table_shows_creator_and_greys_out_others(self):
        with tempfile.TemporaryDirectory() as temp:
            db = self._db_with_users(Path(temp) / "p.db")
            db.create_record("2026-11-01", "单位刷卡", "单位", "客户甲", ITEMS, operator="张三")

            li = {"id": 2, "name": "李四", "is_admin": False}
            window = MainWindow(db, li)
            self.assertEqual(window.query_table.item(0, 8).text(), "张三")
            self.assertIn("只有本人或管理员", window.query_table.item(0, 8).toolTip())
            window.close()

            admin = {"id": 3, "name": "王管理", "is_admin": True}
            window_admin = MainWindow(db, admin)
            self.assertEqual(window_admin.query_table.item(0, 8).text(), "张三")
            self.assertEqual(window_admin.query_table.item(0, 8).toolTip(), "")
            window_admin.close()


if __name__ == "__main__":
    unittest.main()
