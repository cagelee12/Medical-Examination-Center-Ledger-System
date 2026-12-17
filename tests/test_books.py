# -*- coding: utf-8 -*-
"""账目正确性验收：单项准确、返款准确、月度汇总对得上。

历史 Excel 只是流程样本，这里的断言全部基于「软件自己写的账」，
不依赖任何旧账数字。
"""
import os
import random
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ledger.books import check_books
from ledger.database import Database, calculate_refund_cents

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ITEMS = ("general", "c14", "ultrasound", "ecg", "doppler", "lab")


def line(code, quantity, price_cents, refund_cents):
    return {"code": code, "quantity": quantity,
            "unit_price_cents": price_cents, "refund_cents": refund_cents}


class AccountBookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "books.db")

    def tearDown(self):
        self.temp.cleanup()

    # ---------- 第 1、2 层：单条记录与单行明细 ----------

    def test_single_record_is_exact_to_the_cent(self):
        record_id = self.db.create_record(
            "2026-10-08", "钱条", "某某单位", "张三",
            [line("general", 1, 0, 0),
             line("doppler", 3, 10000, 3000),
             line("c14", 2, 12000, 1800)])
        record = self.db.get_record(record_id)

        finals = [item["final_amount_cents"] for item in record["items"]]
        self.assertEqual(finals, [0, 9000, 3600])
        self.assertEqual(record["total_cents"], sum(finals))

        result = check_books(self.db)
        self.assertTrue(result.ok, [f.message for f in result.findings])
        self.assertEqual(result.book_cents, record["total_cents"])
        self.assertEqual(result.detail_cents, record["total_cents"])
        self.assertEqual(result.item_count, 3)

    def test_many_records_keep_five_totals_identical(self):
        rng = random.Random(20261103)
        for index in range(120):
            quantity = rng.randint(1, 4)
            refund = rng.choice([0, 1200, 1800, 3000, 3367, 9999])
            # allow_loss=True：随机数据里普检单价 0、返款可能超过实收。
            # 本测试校验"五种汇总口径是否一致"，不是业务合规。
            self.db.create_record(
                f"2026-10-{index % 28 + 1:02d}", rng.choice(["钱条", "禾连"]),
                f"单位{index % 5}", f"客户{index}",
                [line("general", quantity, 0, refund),
                 line("lab", 1, 5600, 2800)], allow_loss=True)

        result = check_books(self.db)
        self.assertTrue(result.ok, [f.message for f in result.findings])
        self.assertEqual(result.record_count, 120)
        values = {value for _label, value in result.totals()}
        self.assertEqual(len(values), 1, f"五条汇总口径出现分歧：{result.totals()}")
        self.assertEqual(result.book_cents, result.detail_cents)
        self.assertEqual(result.item_sum_cents, result.detail_cents)
        self.assertEqual(result.month_sum_cents, result.detail_cents)
        self.assertEqual(result.stats_cents, result.detail_cents)

    # ---------- 篡改检测：必须准确定位到记录/明细 ----------

    def test_tampered_record_total_is_reported_with_record_id(self):
        record_id = self.db.create_record("2026-10-09", "钱条", "A单位", "李四",
                                          [line("doppler", 2, 10000, 3000)])
        with self.db.session() as conn:
            conn.execute("UPDATE records SET total_cents = total_cents + 1 WHERE id=?", (record_id,))

        result = check_books(self.db)
        self.assertFalse(result.ok)
        codes = [f.code for f in result.findings]
        self.assertIn("RECORD_TOTAL", codes)
        finding = next(f for f in result.findings if f.code == "RECORD_TOTAL")
        self.assertEqual(finding.record_id, record_id)
        self.assertEqual(finding.diff_cents, 1)
        self.assertIn("0.01", finding.message)

    def test_negative_item_final_is_reported_with_item_id(self):
        """v1.12 起折后是人工填写的，不再校验「= 每份返款 × 数量」；
        自检只拦真正不成立的金额：负数。"""
        record_id = self.db.create_record("2026-10-09", "钱条", "A单位", "李四",
                                          [line("doppler", 2, 10000, 3000)])
        item_id = self.db.get_record(record_id)["items"][0]["id"]
        with self.db.session() as conn:
            conn.execute("UPDATE record_items SET final_amount_cents=? WHERE id=?",
                         (-1, item_id))

        result = check_books(self.db)
        self.assertFalse(result.ok)
        finding = next(f for f in result.findings if f.code == "ITEM_FINAL")
        self.assertEqual(finding.item_id, item_id)
        self.assertEqual(finding.record_id, record_id)
        self.assertIn("负", finding.message)

    def test_record_without_items_but_with_money_is_failure(self):
        with self.db.session() as conn:
            conn.execute(
                "INSERT INTO records(record_date, channel, unit, name, total_cents, created_at, "
                "updated_at) VALUES ('2026-10-10', '钱条', '', '王五', 5000, '', '')")
        result = check_books(self.db)
        self.assertFalse(result.ok)
        self.assertIn("EMPTY_RECORD", [f.code for f in result.findings])

    # ---------- 第 3 层：区间、渠道、月度 ----------

    def test_month_boundary_does_not_leak(self):
        self.db.create_record("2026-09-30", "钱条", "", "九月末", [line("doppler", 1, 10000, 3000)])
        self.db.create_record("2026-10-01", "钱条", "", "十月初", [line("doppler", 2, 10000, 3000)])

        september = check_books(self.db, "2026-09-01", "2026-09-30")
        october = check_books(self.db, "2026-10-01", "2026-10-31")
        self.assertEqual(september.record_count, 1)
        self.assertEqual(september.book_cents, 3000)
        self.assertEqual(october.record_count, 1)
        self.assertEqual(october.book_cents, 6000)
        self.assertTrue(september.ok and october.ok)
        self.assertEqual(september.book_cents + october.book_cents,
                         check_books(self.db).book_cents)

    def test_channel_filter_matches_stats_page(self):
        self.db.create_record("2026-10-02", "钱条", "", "甲", [line("doppler", 1, 10000, 3000)])
        self.db.create_record("2026-10-02", "禾连", "", "乙", [line("doppler", 2, 10000, 3000)])

        qiantiao = check_books(self.db, "", "", "钱条")
        helian = check_books(self.db, "", "", "禾连")
        all_channels = check_books(self.db)
        self.assertEqual(qiantiao.book_cents, 3000)
        self.assertEqual(helian.book_cents, 6000)
        self.assertEqual(qiantiao.book_cents + helian.book_cents, all_channels.book_cents)
        self.assertTrue(qiantiao.ok and helian.ok and all_channels.ok)

    def test_orphan_item_is_flagged_without_breaking_totals(self):
        self.db.create_record("2026-10-03", "钱条", "", "丙", [line("doppler", 1, 10000, 3000)])
        raw = sqlite3.connect(Path(self.temp.name) / "books.db")  # 不启用外键，模拟历史脏数据
        with raw:
            raw.execute(
                "INSERT INTO record_items(record_id, item_code, item_name, quantity, "
                "unit_price_cents, refund_cents, final_amount_cents) "
                "VALUES (999999, 'doppler', '多普勒', 1, 10000, 3000, 3000)")
        raw.close()

        result = check_books(self.db)
        self.assertTrue(result.ok, "孤儿明细不进汇总，不应判为金额不一致")
        self.assertIn("ORPHAN_ITEM", [f.code for f in result.findings])

    def test_zero_refund_items_still_reconcile(self):
        """普检这类 0 返款项目是正常业务，不该被当成差异。"""
        self.db.create_record("2026-10-04", "钱条", "", "丁", [line("general", 1, 0, 0)])
        result = check_books(self.db)
        self.assertTrue(result.ok)
        self.assertEqual(result.book_cents, 0)
        self.assertEqual(result.detail_cents, 0)


class LineMathTests(unittest.TestCase):
    """返款链路只有一处算法：final = 每份返款 × 数量，整数分，无浮点。"""

    def test_refund_is_integer_multiplication(self):
        cases = [(3367, 3, 10101), (1, 99, 99), (0, 5, 0), (999999, 4, 3999996)]
        for refund, quantity, expected in cases:
            self.assertEqual(calculate_refund_cents(refund, quantity), expected)

    def test_cents_uses_decimal_not_binary_float(self):
        from ledger.main_window import cents
        self.assertEqual(cents(0.29), 29)
        self.assertEqual(cents(1.15), 115)
        self.assertEqual(cents("2.675"), 268)
        self.assertEqual(cents(1234.56), 123456)


class EntryAmountEditTests(unittest.TestCase):
    """折后金额由人直接填：界面显示多少就入库多少，不再反推每份返款。

    v1.12 之前折后 = 每份返款 × 数量，数量除不尽时会把 100 元改成 99.99；
    现在折后是人工填写的诊断费，填 100 就是 100，一分不差。
    """

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _window(self, temp):
        from ledger.main_window import MainWindow
        window = MainWindow(Database(Path(temp) / "ui.db"))
        return window

    def test_final_is_stored_exactly_as_typed(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            window.quantity_spin.setValue(3)
            window.final_spin.setValue(100.00)

            # 3 份共 100 元：不再被拆成 33.33×3=99.99
            self.assertEqual(round(window.final_spin.value(), 2), 100.00)
            self.assertIn("100.00", window.line_preview.text())

            line_data = window._current_line()
            self.assertEqual(line_data["final_amount_cents"], 10000)
            self.assertNotIn("refund_cents", line_data)

    def test_quantity_change_does_not_touch_final(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            window.quantity_spin.setValue(2)
            window.final_spin.setValue(18.20)
            window.quantity_spin.setValue(3)
            # 折后是手填值，改数量不重算
            self.assertEqual(round(window.final_spin.value(), 2), 18.20)

    def test_entry_total_is_sum_of_typed_finals(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            window.entry_lines = [
                {"code": "chest", "quantity": 1, "unit_price_cents": 8000,
                 "final_amount_cents": 3000},
                {"code": "lab", "quantity": 2, "unit_price_cents": 5000,
                 "final_amount_cents": 2500},
            ]
            self.assertEqual(window.entry_total_cents(), 5500)
            self.assertEqual(window.entry_gross_cents(), 18000)


class VerifyButtonTests(unittest.TestCase):
    """统计页「账目自检」按钮：余额一致时给结论，不一致时给出记录号。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _window(self, temp, db):
        from ledger.main_window import MainWindow
        window = MainWindow(db)
        window.stats_start.setDate(window.stats_start.date().fromString("2026-10-01", "yyyy-MM-dd"))
        window.stats_end.setDate(window.stats_end.date().fromString("2026-10-31", "yyyy-MM-dd"))
        return window

    def test_dialog_lists_records_by_operator(self):
        """自检弹窗：按记账人列出账目，金额只统计实收。"""
        from ledger.main_window import AuditByOperatorDialog
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "ui.db")
            db.create_record("2026-10-08", "钱条", "", "甲",
                             [line("doppler", 2, 10000, 3000)], operator="李刻勤")
            db.create_record("2026-10-09", "钱条", "", "乙",
                             [line("doppler", 1, 10000, 3000)], operator="王梦")
            dialog = AuditByOperatorDialog(db, "2026-10-01", "2026-10-31", "")
            try:
                self.assertEqual(dialog.table.rowCount(), 2, "默认列出全部记账人的账")
                self.assertIn("实收合计", dialog.summary.text())

                dialog.operator_combo.setCurrentIndex(
                    dialog.operator_combo.findData("李刻勤"))
                self.assertEqual(dialog.table.rowCount(), 1)
                self.assertEqual(dialog.table.item(0, 4).text(), "甲")
                # 实收 = 单价 × 数量 = 100 × 2 = 200（没有套餐打包价）
                self.assertEqual(dialog.table.item(0, 5).text(), "¥200.00")
                self.assertIn("¥200.00", dialog.summary.text())
            finally:
                dialog.close()

    def test_dialog_uses_package_charge(self):
        """有套餐打包价时按打包价算实收，不用标价。"""
        from ledger.main_window import AuditByOperatorDialog
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "ui.db")
            db.create_record("2026-10-08", "钱条", "", "甲",
                             [line("doppler", 2, 10000, 3000)],
                             operator="李刻勤", charge_cents=8000, package_name="健康证")
            dialog = AuditByOperatorDialog(db, "2026-10-01", "2026-10-31", "")
            try:
                self.assertEqual(dialog.table.item(0, 3).text(), "健康证",
                                 "单位为空时显示套餐名")
                self.assertEqual(dialog.table.item(0, 5).text(), "¥80.00")
                self.assertIn("¥80.00", dialog.summary.text())
            finally:
                dialog.close()


class DataCheckLineTests(unittest.TestCase):
    """S8：账目自检对话框顶部的只读数据校验（独立重算折后/实收各出口）。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _dialog(self, db, start="2026-10-01", end="2026-10-31"):
        from ledger.main_window import AuditByOperatorDialog
        return AuditByOperatorDialog(db, start, end, "")

    def test_consistent_books_show_pass_and_no_detail_button(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "ui.db")
            db.create_record("2026-10-08", "钱条", "", "甲",
                             [line("doppler", 2, 10000, 3000)], operator="李刻勤")
            dialog = self._dialog(db)
            try:
                self.assertIn("数据校验：通过", dialog.check_label.text())
                self.assertTrue(dialog.check_detail_button.isHidden())
                self.assertEqual(dialog._check_findings, [])
            finally:
                dialog.close()

    def test_inconsistent_books_show_failure_and_details(self):
        from PySide6.QtWidgets import QMessageBox
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "ui.db")
            rid = db.create_record("2026-10-08", "钱条", "", "甲",
                                   [line("doppler", 2, 10000, 3000)], operator="李刻勤")
            # 直接改坏记录合计，制造「记录合计 ≠ 明细合计」的账面不一致
            with db.session() as conn:
                conn.execute("UPDATE records SET total_cents = total_cents + 100 WHERE id=?", (rid,))
            dialog = self._dialog(db)
            try:
                text = dialog.check_label.text()
                self.assertIn("数据校验：发现", text)
                self.assertIn("异常", text)
                self.assertFalse(dialog.check_detail_button.isHidden())
                self.assertTrue(any(f.code == "RECORD_TOTAL" for f in dialog._check_findings))
                with mock.patch.object(QMessageBox, "warning") as warn:
                    dialog._show_check_details()
                warn.assert_called_once()
                self.assertIn("记录合计", warn.call_args[0][2])
            finally:
                dialog.close()

    def test_check_books_error_does_not_break_dialog(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "ui.db")
            db.create_record("2026-10-08", "钱条", "", "甲",
                             [line("doppler", 2, 10000, 3000)], operator="李刻勤")
            with mock.patch("ledger.books.check_books", side_effect=RuntimeError("校验炸了")):
                dialog = self._dialog(db)
            try:
                self.assertIn("数据校验：未能完成", dialog.check_label.text())
                self.assertIn("校验炸了", dialog.check_label.text())
                self.assertEqual(dialog.table.rowCount(), 1, "校验失败不影响逐人核对列表")
            finally:
                dialog.close()

if __name__ == "__main__":
    unittest.main()
