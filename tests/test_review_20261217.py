# -*- coding: utf-8 -*-
"""2026-12-17 第三批修复回归测试。

- S3：导入失败回滚后不残留自动新建项目/批次/问题单
- S4：DUP_ROW 指纹纳入折后金额（同价不同折后不算重复）
- M3：被套餐模板引用的项目不能删除
- M2：删除记录时清理挂在它名下的 import_issues
- M5：金额解析支持半角千分位逗号
- M8：恢复默认价 / 导出遇到数据库异常给提示，不把异常抛出槽函数
"""
import os
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

import openpyxl

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from ledger.database import Database
from ledger.importer import import_workbook, to_cents, to_decimal


def _book(rows, title="钱条"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title
    for row in rows:
        ws.append(row)
    return wb


class ImportFailureCleanupTests(unittest.TestCase):
    """S3：写库失败整体回滚时，本次自动新建的项目/批次/问题单一并撤回。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "s3.db")

    def tearDown(self):
        self.temp.cleanup()

    def test_failed_import_removes_auto_created_item_and_batch(self):
        path = Path(self.temp.name) / "fail.xlsx"
        _book([
            ["日期", "姓名", "金额", "新项目甲", "折后"],
            ["8.1", "张三", 100, 50, 30],
        ]).save(path)
        # 让写库事务失败：records 表挂一个必报错的触发器
        with self.db.session() as conn:
            conn.execute(
                "CREATE TRIGGER fail_records BEFORE INSERT ON records "
                "BEGIN SELECT RAISE(ABORT, 'boom'); END")
        reports, _ = import_workbook(self.db, path, year=2026)
        rep = reports[0]
        self.assertEqual(rep.status, "FAILED")
        self.assertNotIn("新项目甲", {i["name"] for i in self.db.get_items()},
                         "失败回滚后不能残留自动新建项目")
        self.assertEqual(self.db.get_import_batches(), [], "失败批次不能残留")
        with self.db.session() as conn:
            n = conn.execute("SELECT COUNT(*) FROM import_issues").fetchone()[0]
        self.assertEqual(n, 0, "失败批次的问题单不能残留")


class DuplicateFingerprintFinalTests(unittest.TestCase):
    """S4：同一行「折后」不同是两笔真实业务，不能判成重复行。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "s4.db")

    def tearDown(self):
        self.temp.cleanup()

    def test_same_price_different_final_not_flagged_duplicate(self):
        path = Path(self.temp.name) / "dup.xlsx"
        _book([
            ["日期", "姓名", "金额", "化验原价", "折后"],
            ["8.1", "张三", 100, 50, 20],
            ["8.1", "张三", 100, 50, 30],
        ]).save(path)
        reports, _ = import_workbook(self.db, path, year=2026)
        rep = reports[0]
        self.assertEqual(rep.rows_duplicate, 0)
        self.assertEqual([i for i in rep.issues if i["code"] == "DUP_ROW"], [])
        self.assertEqual(len(self.db.list_records(channel="钱条")), 2)

    def test_identical_rows_still_flagged_duplicate(self):
        path = Path(self.temp.name) / "same.xlsx"
        _book([
            ["日期", "姓名", "金额", "化验原价", "折后"],
            ["8.1", "张三", 100, 50, 20],
            ["8.1", "张三", 100, 50, 20],
        ]).save(path)
        reports, _ = import_workbook(self.db, path, year=2026)
        rep = reports[0]
        self.assertEqual(rep.rows_duplicate, 1)
        self.assertEqual(len([i for i in rep.issues if i["code"] == "DUP_ROW"]), 1)


class ItemDeletePackageGuardTests(unittest.TestCase):
    """M3：项目被套餐模板引用时禁止删除，避免套餐缺项却照收打包价。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "m3.db")

    def tearDown(self):
        self.temp.cleanup()

    def test_item_referenced_by_package_cannot_be_deleted(self):
        code = self.db.add_item("套餐专用甲", 1000, 0)
        pid = self.db.save_package(
            "测试套餐",
            [{"code": code, "quantity": 1, "unit_price_cents": 1000,
              "final_amount_cents": 0}],
            charge_cents=800)
        with self.assertRaises(ValueError) as ctx:
            self.db.delete_item(code)
        self.assertIn("套餐", str(ctx.exception))
        self.assertIn(code, {i["code"] for i in self.db.get_items()})

        # 从套餐里移除后可以删
        self.db.save_package(
            "测试套餐",
            [{"code": "chest", "quantity": 1, "unit_price_cents": 4700,
              "final_amount_cents": 0}],
            package_id=pid, charge_cents=800)
        self.db.delete_item(code)
        self.assertNotIn(code, {i["code"] for i in self.db.get_items()})


class DeleteRecordIssueCleanupTests(unittest.TestCase):
    """M2：删除记录时一并清掉挂在它名下的问题单。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "m2.db")

    def tearDown(self):
        self.temp.cleanup()

    def test_delete_record_removes_attached_import_issues(self):
        path = Path(self.temp.name) / "neg.xlsx"
        _book([
            ["日期", "姓名", "金额", "化验原价", "折后"],
            ["8.1", "张三", 100, 50, -30],
        ]).save(path)
        import_workbook(self.db, path, year=2026)
        rid = self.db.list_records(channel="钱条")[0]["id"]
        with self.db.session() as conn:
            before = conn.execute(
                "SELECT COUNT(*) FROM import_issues WHERE record_id=?", (rid,)).fetchone()[0]
        self.assertGreater(before, 0)

        self.db.delete_record(rid)

        with self.db.session() as conn:
            after = conn.execute(
                "SELECT COUNT(*) FROM import_issues WHERE record_id=?", (rid,)).fetchone()[0]
        self.assertEqual(after, 0)


class ThousandsSeparatorTests(unittest.TestCase):
    """M5：金额文本里的半角千分位逗号要能解析。"""

    def test_parser_accepts_halfwidth_commas(self):
        self.assertEqual(to_decimal("1,234.56"), Decimal("1234.56"))
        self.assertEqual(to_cents("1,234.56"), (123456, False, Decimal(0)))

    def test_import_parses_amount_with_commas(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "m5.db")
            path = Path(temp) / "comma.xlsx"
            _book([
                ["日期", "姓名", "金额", "化验原价", "折后"],
                ["8.1", "张三", "1,000.00", "1,234.56", "1,000.00"],
            ]).save(path)
            reports, _ = import_workbook(db, path, year=2026)
            self.assertEqual(reports[0].rows_imported, 1)
            rid = db.list_records(channel="钱条")[0]["id"]
            item = db.get_record(rid)["items"][0]
            self.assertEqual(item["unit_price_cents"], 123456)
            self.assertEqual(item["final_amount_cents"], 100000)


class SlotErrorGuardTests(unittest.TestCase):
    """M8：槽函数遇数据库异常时给提示，不把异常抛出去。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        import app as appmod
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "m8.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        self.user = self.db.verify_user("李刻勤", "1234")
        self.win = None

    def tearDown(self):
        if self.win is not None:
            for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
                timer = getattr(self.win, attr, None)
                if timer is not None:
                    timer.stop()
            self.win.close()
        self.temp.cleanup()

    def _window(self):
        from ledger.main_window import MainWindow
        with mock.patch.object(QMessageBox, "information", return_value=QMessageBox.Ok), \
             mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok), \
             mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            self.win = MainWindow(self.db, self.user)
        return self.win

    def test_reset_prices_db_error_warns_instead_of_crashing(self):
        win = self._window()
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
             mock.patch.object(self.db, "reset_prices",
                               side_effect=sqlite3.OperationalError("database is locked")), \
             mock.patch.object(QMessageBox, "warning") as warn:
            win.reset_prices()
        warn.assert_called_once()
        self.assertEqual(warn.call_args[0][1], "恢复未完成")
        self.assertIn("locked", warn.call_args[0][2])

    def test_export_db_error_warns_instead_of_crashing(self):
        win = self._window()
        path = str(Path(self.temp.name) / "out.xlsx")
        with mock.patch("ledger.exporter.export_excel",
                        side_effect=sqlite3.OperationalError("database is locked")), \
             mock.patch.object(QMessageBox, "warning") as warn:
            win._do_export(path, {})
        warn.assert_called_once()
        self.assertEqual(warn.call_args[0][1], "导出未完成")
        self.assertIn("locked", warn.call_args[0][2])


if __name__ == "__main__":
    unittest.main()
