"""审查报告 P0 修复的回归测试：迁移前备份、备份防自指、查重追加立即落盘。"""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from ledger.database import Database


class MigrationBackupTests(unittest.TestCase):
    def test_legacy_schema_is_backed_up_before_migration(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "legacy.db"
            conn = sqlite3.connect(path)
            conn.executescript(
                "CREATE TABLE items (code TEXT PRIMARY KEY, name TEXT NOT NULL,"
                " price_cents INTEGER NOT NULL DEFAULT 0,"
                " discount_percent INTEGER NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL);"
                "INSERT INTO items(code,name,price_cents,discount_percent,sort_order)"
                " VALUES('general','普检',0,0,1);")
            conn.commit()
            conn.close()

            Database(path)

            backups = list(Path(temp).glob("legacy.bak-migrate-*.db"))
            self.assertEqual(len(backups), 1, "迁移前必须留一份备份")
            check = sqlite3.connect(path)
            try:
                cols = {r[1] for r in check.execute("PRAGMA table_info(items)")}
            finally:
                check.close()
            self.assertIn("refund_cents", cols, "迁移应已执行")

    def test_backup_when_late_added_column_missing(self):
        """判定集合必须覆盖后续版本才加的列：漏判会不备份就改历史数据。"""
        late_columns = [
            ("records", "charge_cents"),
            ("records", "package_name"),
            ("record_items", "charge_cents"),
            ("record_items", "from_package"),
            ("channels", "is_fixed"),
            ("channels", "enabled"),
            ("packages", "charge_cents"),
            ("package_items", "final_amount_cents"),
        ]
        for table, column in late_columns:
            with self.subTest(table=table, column=column):
                with tempfile.TemporaryDirectory() as temp:
                    path = Path(temp) / "late.db"
                    Database(path)  # 当前结构建库
                    conn = sqlite3.connect(path)
                    conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
                    conn.commit()
                    conn.close()

                    Database(path)  # 再次打开：缺列 → 必须先备份再迁移

                    backups = list(Path(temp).glob("late.bak-migrate-*.db"))
                    self.assertEqual(len(backups), 1, f"缺 {table}.{column} 时应先备份")
                    check = sqlite3.connect(path)
                    try:
                        cols = {r[1] for r in check.execute(f"PRAGMA table_info({table})")}
                    finally:
                        check.close()
                    self.assertIn(column, cols, "迁移应已补回该列")


class BackupSelfTargetTests(unittest.TestCase):
    def test_backup_to_same_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "self.db"
            db = Database(path)
            with self.assertRaises(ValueError):
                db.backup(path)


class DuplicateAppendPersistTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_append_choice_writes_to_database_immediately(self):
        from ledger.main_window import DuplicateCustomerDialog, MainWindow

        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "append.db")
            owner = {"id": 1, "name": "张三", "is_admin": False}
            other = {"id": 2, "name": "李四", "is_admin": False}

            first = MainWindow(db, owner)
            first.name_edit.setText("客户甲")
            first.unit_edit.setText("示例公司")
            first.item_combo.setCurrentIndex(first.item_combo.findData("general"))
            first.add_entry_line()
            self.assertTrue(first._save_record_now())
            record_id = first.current_record_id
            before = len(db.get_record(record_id)["items"])

            second = MainWindow(db, other)
            second.name_edit.setText("客户甲")
            second.unit_edit.setText("示例公司")
            second.item_combo.setCurrentIndex(second.item_combo.findData("mri"))
            second.add_entry_line()

            def fake_exec(dialog):
                dialog.choice = "append"
                dialog.target_id = record_id
                return 0

            original_exec = DuplicateCustomerDialog.exec
            original_info = QMessageBox.information
            DuplicateCustomerDialog.exec = fake_exec
            QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
            try:
                saved = second._save_record_now()
            finally:
                DuplicateCustomerDialog.exec = original_exec
                QMessageBox.information = original_info

            self.assertTrue(saved)
            items = db.get_record(record_id)["items"]
            self.assertEqual(len(items), before + 1, "追加行必须立刻写入数据库")
            self.assertFalse(second.entry_dirty)


if __name__ == "__main__":
    unittest.main()
