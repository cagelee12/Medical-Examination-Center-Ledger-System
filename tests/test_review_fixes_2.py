# -*- coding: utf-8 -*-
"""复审问题修复的回归测试（第二批）。

覆盖六项：
1. L01 旧库缺列（连 discount_percent 都没有）时迁移不再抛 no such column；
2. L02 待查状态机闭环：问题关闭后记录转 ok，自检不再谎报"完全对得上"；
3. L03 update_record 改增量写入，不再删掉别人追加的行；
4. L04 查重取消返回独立的三态，不再被当成保存失败；
5. L05 金额校验统一走 money_guard.validate_line；
6. U02/U03 界面宽度收敛。
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QDate, QPoint
from PySide6.QtWidgets import QApplication

import app as appmod
from ledger import money_guard as mg
from ledger.books import check_books
from ledger.database import Database
from ledger.main_window import SAVE_CANCEL, MainWindow

ITEM = {"code": "doppler", "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3000}


class LegacySchemaWithoutDiscountTests(unittest.TestCase):
    """最老的原型库：items / record_items 都没有 discount_percent。"""

    def test_migration_does_not_crash_on_missing_discount_column(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "ancient.db"
            conn = sqlite3.connect(path)
            conn.executescript(
                "CREATE TABLE items (code TEXT PRIMARY KEY, name TEXT NOT NULL,"
                " price_cents INTEGER NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL);"
                "CREATE TABLE record_items (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " record_id INTEGER NOT NULL, item_code TEXT NOT NULL,"
                " item_name TEXT NOT NULL, quantity INTEGER NOT NULL,"
                " unit_price_cents INTEGER NOT NULL, final_amount_cents INTEGER NOT NULL);"
                "INSERT INTO items VALUES('doppler','彩超',10000,1);"
            )
            conn.commit()
            conn.close()

            Database(path)  # 关键：不能抛 sqlite3.OperationalError

            check = sqlite3.connect(path)
            try:
                item_cols = {r[1] for r in check.execute("PRAGMA table_info(items)")}
                line_cols = {r[1] for r in check.execute("PRAGMA table_info(record_items)")}
            finally:
                check.close()
            self.assertIn("refund_cents", item_cols)
            self.assertIn("refund_cents", line_cols)
            self.assertIn("created_by", line_cols)

    def test_discount_migration_still_converts_when_column_exists(self):
        """有 discount_percent 的老库仍按折扣折算，不是简单置 0。"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "v12.db"
            conn = sqlite3.connect(path)
            conn.executescript(
                "CREATE TABLE items (code TEXT PRIMARY KEY, name TEXT NOT NULL,"
                " price_cents INTEGER NOT NULL DEFAULT 0, discount_percent INTEGER NOT NULL DEFAULT 0,"
                " sort_order INTEGER NOT NULL);"
                "INSERT INTO items VALUES('doppler','彩超',10000,30,1);"
            )
            conn.commit()
            conn.close()

            db = Database(path)
            items = {item["code"]: item for item in db.get_items()}
            self.assertEqual(items["doppler"]["refund_cents"], 3000)


class AmountValidationTests(unittest.TestCase):
    """L05：界面与数据库共用 money_guard.validate_line 这一套规则。"""

    def test_validate_line_flags_negative_and_over_refund(self):
        issues, blocked = mg.validate_line(1, 10000, -3000)
        self.assertFalse(blocked)
        self.assertIn("NEG_AMOUNT", [i.code for i in issues])

        # v1.12：折后大于单价不再算异常（每人折扣比例不同）
        issues, blocked = mg.validate_line(1, 8000, 12000)
        self.assertFalse(blocked)
        self.assertEqual([i.code for i in issues], [])

    def test_validate_line_blocks_non_positive_quantity(self):
        for quantity in (0, -1):
            issues, blocked = mg.validate_line(quantity, 10000, 3000)
            self.assertTrue(blocked, f"数量 {quantity} 必须被拦住")
            self.assertEqual(issues[0].code, "QUANTITY_INVALID")

    def test_clean_line_has_no_issue(self):
        issues, blocked = mg.validate_line(2, 10000, 3000)
        self.assertFalse(blocked)
        self.assertEqual(issues, [])

    def test_database_accepts_final_above_price(self):
        """v1.12：折后是给科室的诊断费，按个人折扣比例而定，可以大于原价，不再拒绝。"""
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "guard.db")
            # 行实收 15000：折后 12000 仍大于原价 8000，但不超实收（v1.16 规则）
            record_id = db.create_record(
                "2026-11-04", "单位刷卡", "", "张三",
                [{"code": "doppler", "quantity": 1, "unit_price_cents": 8000,
                  "charge_cents": 15000, "refund_cents": 12000}])
            record = db.get_record(record_id)
            self.assertEqual(record["items"][0]["final_amount_cents"], 12000)
            self.assertEqual(record["total_cents"], 12000)


class IncrementalUpdateTests(unittest.TestCase):
    """L03：整条修改不再 DELETE 全表重插。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "inc.db")
        self.zhang = {"id": 1, "name": "张三", "is_admin": False}
        self.li = {"id": 2, "name": "李四", "is_admin": False}
        self.record_id = self.db.create_record(
            "2026-11-04", "单位刷卡", "示例公司", "客户甲", [ITEM], operator="张三")

    def tearDown(self):
        self.temp.cleanup()

    def _lines(self):
        return self.db.get_record(self.record_id)["items"]

    def test_full_edit_keeps_others_appended_line(self):
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "mri", "quantity": 1, "unit_price_cents": 0, "refund_cents": 0}],
            actor=self.li,
        )
        first_id = self._lines()[0]["id"]

        # 张三只改自己那行，界面上并没有把李四的行删掉
        self.db.update_record(
            self.record_id, "2026-11-04", "单位刷卡", "示例公司", "客户甲",
            [{"id": first_id, "code": "doppler", "quantity": 3,
              "unit_price_cents": 10000, "refund_cents": 3000},
             {"id": self._lines()[1]["id"], "code": "mri", "quantity": 1,
              "unit_price_cents": 0, "refund_cents": 0}],
            operator="张三", actor=self.zhang)

        lines = self._lines()
        self.assertEqual(len(lines), 2, "别人追加的行不能被静默删掉")
        self.assertEqual(lines[0]["id"], first_id, "已有行的 id 必须保持不变")
        self.assertEqual(lines[0]["quantity"], 3)
        self.assertEqual(lines[1]["created_by"], "李四", "改内容不等于抢归属")
        self.assertEqual(self.db.get_record(self.record_id)["total_cents"], 9000)

    def test_line_ids_are_stable_across_saves(self):
        self.db.update_record(
            self.record_id, "2026-11-04", "单位刷卡", "示例公司", "客户甲",
            [{"id": self._lines()[0]["id"], "code": "doppler", "quantity": 2,
              "unit_price_cents": 10000, "refund_cents": 3000}],
            operator="张三", actor=self.zhang)
        self.db.update_record(
            self.record_id, "2026-11-04", "单位刷卡", "示例公司", "客户甲",
            [{"id": self._lines()[0]["id"], "code": "doppler", "quantity": 4,
              "unit_price_cents": 10000, "refund_cents": 3000}],
            operator="张三", actor=self.zhang)
        lines = self._lines()
        self.assertEqual(len(lines), 1, "反复保存不能累积出重复行")
        self.assertEqual(lines[0]["quantity"], 4)

    def test_explicit_deleted_ids_still_remove_line(self):
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "mri", "quantity": 1, "unit_price_cents": 0, "refund_cents": 0}],
            actor=self.li,
        )
        lines = self._lines()
        self.db.update_record(
            self.record_id, "2026-11-04", "单位刷卡", "示例公司", "客户甲",
            [{"id": lines[0]["id"], "code": "doppler", "quantity": 1,
              "unit_price_cents": 10000, "refund_cents": 3000}],
            operator="张三", actor=self.zhang, deleted_ids=[lines[1]["id"]])
        self.assertEqual([x["item_code"] for x in self._lines()], ["doppler"])

    def test_missing_created_by_does_not_wipe_ownership(self):
        """旧路径的全量替换会把 created_by 写空；增量路径必须保留。"""
        self.db.update_record(
            self.record_id, "2026-11-04", "单位刷卡", "示例公司", "客户甲",
            [{"id": self._lines()[0]["id"], "code": "doppler", "quantity": 1,
              "unit_price_cents": 10000, "refund_cents": 3000}],
            operator="", actor=None)
        self.assertEqual(self._lines()[0]["created_by"], "张三")


class PendingStatusTests(unittest.TestCase):
    """L02：pending 必须能关掉，且自检不能在有 pending 时说"完全对得上"。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "pending.db")
        self.record_id = self.db.create_record(
            "2026-11-04", "单位刷卡", "", "待查客户",
            [{"code": "doppler", "quantity": 1, "unit_price_cents": 10000,
              "refund_cents": 3000}], operator="导入")
        batch = self.db.create_import_batch("x.xlsx", "单位刷卡", 2026, "导入")
        self.batch_id = batch
        with self.db.session() as conn:
            conn.execute("UPDATE records SET check_status='pending', import_batch_id=? WHERE id=?",
                         (batch, self.record_id))
        self.db.add_import_issues(batch, [{
            "record_id": self.record_id, "sheet": "单位刷卡", "row_no": 7,
            "severity": "REVIEW", "code": "NEG_AMOUNT", "title": "金额为负数",
            "message": "金额为负", "amount_cents": 3000, "raw": {},
        }])

    def tearDown(self):
        self.temp.cleanup()

    def test_pending_record_is_listed(self):
        rows = self.db.get_pending_records("2026-11-01", "2026-11-30", "")
        self.assertEqual([r["id"] for r in rows], [self.record_id])
        self.assertEqual(rows[0]["issue_titles"], "金额为负数")

    def test_check_books_refuses_to_pass_with_pending(self):
        result = check_books(self.db, "2026-11-01", "2026-11-30", "")
        self.assertEqual(result.fail_count, 0, "金额本身是一致的")
        self.assertFalse(result.ok, "有 pending 就不能宣布通过")
        self.assertEqual(result.pending_count, 1)
        self.assertEqual(result.pending_cents, 3000)
        self.assertTrue(any(f.code == "PENDING_RECORDS" for f in result.findings))

    def test_resolving_last_issue_turns_record_ok(self):
        issue = self.db.get_import_issues(self.batch_id)[0]
        self.db.resolve_import_issue(issue["id"], "确认是冲销", "李刻勤")
        with self.db.session() as conn:
            status = conn.execute(
                "SELECT check_status FROM records WHERE id=?", (self.record_id,)).fetchone()[0]
        self.assertEqual(status, "ok")
        result = check_books(self.db, "2026-11-01", "2026-11-30", "")
        self.assertTrue(result.ok)

    def test_partial_close_keeps_pending(self):
        self.db.add_import_issues(self.batch_id, [{
            "record_id": self.record_id, "sheet": "单位刷卡", "row_no": 8,
            "severity": "REVIEW", "code": "REFUND_GT_PRICE", "title": "返款大于收费",
            "message": "返款大于收费", "amount_cents": 0, "raw": {},
        }])
        issues = self.db.get_import_issues(self.batch_id)
        self.db.resolve_import_issue(issues[0]["id"], "已核对", "李刻勤")
        with self.db.session() as conn:
            status = conn.execute(
                "SELECT check_status FROM records WHERE id=?", (self.record_id,)).fetchone()[0]
        self.assertEqual(status, "pending", "还有一条问题没关，不能提前转正")

    def test_confirm_records_checked_closes_everything(self):
        count = self.db.confirm_records_checked([self.record_id], operator="李刻勤")
        self.assertEqual(count, 1)
        self.assertEqual(self.db.get_pending_records(), [])
        self.assertEqual(
            len(self.db.get_import_issues(self.batch_id, status="open")), 0)

    def test_legacy_pending_without_issue_can_be_confirmed(self):
        """升级前导入的 pending 没有 record_id 关联，也必须能转正。"""
        with self.db.session() as conn:
            conn.execute("DELETE FROM import_issues")
        self.db.confirm_records_checked([self.record_id], operator="李刻勤")
        with self.db.session() as conn:
            status = conn.execute(
                "SELECT check_status FROM records WHERE id=?", (self.record_id,)).fetchone()[0]
        self.assertEqual(status, "ok")

    def test_import_links_issue_to_record(self):
        """导入写入的问题单必须带上 record_id，否则闭环无从下手。"""
        import openpyxl

        from ledger.importer import import_workbook

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "钱条"
        ws.append(["日期", "姓名", "金额"])
        ws.append(["2026-11-05", "钱条客户", -500])
        path = Path(self.temp.name) / "neg.xlsx"
        wb.save(path)

        reports, _unknown = import_workbook(self.db, path, year=2026)
        report = reports[0]
        rows = self.db.get_import_issues(batch_id=report.batch_id)
        self.assertTrue(rows, "负数金额必须生成问题单")
        self.assertTrue(all(r["record_id"] for r in rows),
                        "已入账行的问题单必须关联到记录")


class CancelSaveTests(unittest.TestCase):
    """L04：用户"取消"不能被当成保存失败。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # 应用级样式表会把所有存活控件重新 polish；全量跑时前面测试留下的窗口
        # 累积上百个，重复设置能卡几分钟，所以整个进程只设一次。
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            cls.app.setStyleSheet(appmod.STYLE)

    def test_cancel_returns_cancel_not_fail(self):
        from ledger.main_window import DuplicateCustomerDialog

        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "cancel.db")
            owner = {"id": 1, "name": "张三", "is_admin": False}
            db.create_record("2026-11-04", "单位刷卡", "示例公司", "客户甲", [ITEM], operator="张三")

            win = MainWindow(db, owner)
            # 查重口径是「同一天 + 同单位 + 同姓名」，表单默认今天；
            # 种子日期写死会让断言随运行日期漂移，这里把表单日期对齐到种子日期。
            win.date_edit.setDate(QDate(2026, 11, 4))
            win.name_edit.setText("客户甲")
            win.unit_edit.setText("示例公司")
            win.item_combo.setCurrentIndex(win.item_combo.findData("doppler"))
            win.add_entry_line()

            def fake_exec(dialog):
                dialog.choice = "cancel"
                return 0

            original = DuplicateCustomerDialog.exec
            DuplicateCustomerDialog.exec = fake_exec
            try:
                result = win._save_record_now()
            finally:
                DuplicateCustomerDialog.exec = original

            self.assertEqual(result, SAVE_CANCEL)
            self.assertEqual(len(db.list_records()), 1, "取消后不能写库")

    def test_cancel_flag_only_suppresses_autosave(self):
        """取消后自动保存不再追问，但手动保存会重新问一次。"""
        from ledger.main_window import DuplicateCustomerDialog

        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "cancel2.db")
            owner = {"id": 1, "name": "张三", "is_admin": False}
            db.create_record("2026-11-04", "单位刷卡", "示例公司", "客户甲", [ITEM], operator="张三")
            win = MainWindow(db, owner)
            win.date_edit.setDate(QDate(2026, 11, 4))   # 与种子记录同一天，避免日期漂移
            win.name_edit.setText("客户甲")
            win.unit_edit.setText("示例公司")
            win.item_combo.setCurrentIndex(win.item_combo.findData("doppler"))
            win.add_entry_line()

            calls = []

            def fake_exec(dialog):
                calls.append(1)
                dialog.choice = "cancel"
                return 0

            original = DuplicateCustomerDialog.exec
            DuplicateCustomerDialog.exec = fake_exec
            try:
                first = win._save_record_now()
                second = win._save_record_now()       # 自动保存重试：抑制，不再弹窗
                win.manual_save_record()              # 手动点保存：必须重新问
            finally:
                DuplicateCustomerDialog.exec = original

            self.assertEqual(first, SAVE_CANCEL)
            self.assertEqual(second, SAVE_CANCEL)
            self.assertEqual(len(calls), 2, "自动保存被抑制一次，手动保存再问一次")


class LayoutWidthTests(unittest.TestCase):
    """U02/U03：表格与下拉框不再铺满整卡。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # 应用级样式表会把所有存活控件重新 polish；全量跑时前面测试留下的窗口
        # 累积上百个，重复设置能卡几分钟，所以整个进程只设一次。
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            cls.app.setStyleSheet(appmod.STYLE)
        cls.temp = tempfile.TemporaryDirectory()
        cls.win = MainWindow(Database(Path(cls.temp.name) / "w.db"),
                             {"id": 1, "name": "李刻勤", "is_admin": True})
        cls.win.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.temp.cleanup()

    def test_channel_table_has_no_artificial_width_cap(self):
        """价格页改成左右分栏后，台账类型表靠布局平分宽度，不再靠限宽。"""
        self.assertEqual(self.win.channel_table.maximumWidth(), 16777215)

    def test_price_page_splits_into_two_columns(self):
        """v1.11.0 改版：价目表（上）与台账类型表（下）上下排列，套餐表不在本页。"""
        win = self.win
        win.nav.setCurrentIndex(3)
        self.app.processEvents()
        top, bottom = win.price_table, win.channel_table
        self.assertTrue(top.isVisible() and bottom.isVisible())
        self.assertLess(top.mapTo(win, QPoint(0, 0)).y(),
                        bottom.mapTo(win, QPoint(0, 0)).y())
        self.assertFalse(win.package_table.isVisible(),
                         "套餐表已拆到独立栏目，价格页里不该再见到它")

    def test_export_channel_combo_is_width_limited(self):
        self.assertLessEqual(self.win.export_channel.maximumWidth(), 260)


class FullScreenRestoresWidthLimitTests(unittest.TestCase):
    """全屏时放开限宽，关闭后必须还原（限宽表在全屏里不能还是窄条）。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # 应用级样式表会把所有存活控件重新 polish；全量跑时前面测试留下的窗口
        # 累积上百个，重复设置能卡几分钟，所以整个进程只设一次。
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            cls.app.setStyleSheet(appmod.STYLE)
        cls.temp = tempfile.TemporaryDirectory()
        cls.win = MainWindow(Database(Path(cls.temp.name) / "fs.db"),
                             {"id": 1, "name": "李刻勤", "is_admin": True})
        cls.win.resize(1420, 900)
        cls.win.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.temp.cleanup()

    def test_max_width_restored_after_close(self):
        from ledger.main_window import FullScreenTableDialog

        table = self.win.channel_table
        self.win.nav.setCurrentIndex(3)
        self.app.processEvents()
        # 价格页已不再限宽，这里临时给一个限宽，验证"放开—还原"机制本身
        table.setMaximumWidth(520)
        self.app.processEvents()
        dialog = FullScreenTableDialog(table, "台账类型", self.win)
        try:
            self.assertEqual(table.maximumWidth(), 16777215, "全屏时必须放开限宽")
        finally:
            dialog.reject()
        self.assertEqual(table.maximumWidth(), 520)
        table.setMaximumWidth(16777215)


if __name__ == "__main__":
    unittest.main()
