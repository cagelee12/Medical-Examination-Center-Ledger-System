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
            self.db.create_record(
                f"2026-10-{index % 28 + 1:02d}", rng.choice(["钱条", "禾连"]),
                f"单位{index % 5}", f"客户{index}",
                [line("general", quantity, 0, refund),
                 line("lab", 1, 5600, 2800)])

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

    def test_tampered_item_final_is_reported_with_item_id(self):
        record_id = self.db.create_record("2026-10-09", "钱条", "A单位", "李四",
                                          [line("doppler", 2, 10000, 3000)])
        item_id = self.db.get_record(record_id)["items"][0]["id"]
        with self.db.session() as conn:
            conn.execute("UPDATE record_items SET final_amount_cents=? WHERE id=?",
                         (6000 + 1, item_id))

        result = check_books(self.db)
        self.assertFalse(result.ok)
        finding = next(f for f in result.findings if f.code == "ITEM_FINAL")
        self.assertEqual(finding.item_id, item_id)
        self.assertEqual(finding.record_id, record_id)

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
    """改折后金额后，界面显示的必须就是入库值（曾静默把 100 存成 99.99）。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _window(self, temp):
        from ledger.main_window import MainWindow
        window = MainWindow(Database(Path(temp) / "ui.db"))
        return window

    def test_undivisible_final_is_shown_and_stored_identically(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            window.quantity_spin.setValue(3)
            window.final_spin.setValue(100.00)

            self.assertEqual(round(window.refund_spin.value(), 2), 33.33)
            self.assertEqual(round(window.final_spin.value(), 2), 99.99)
            self.assertIn("差", window.line_preview.text())

            window.name_edit.setText("测试人")
            line_data = window._current_line()
            self.assertEqual(line_data["refund_cents"], 3333)
            self.assertEqual(calculate_refund_cents(line_data["refund_cents"], 3), 9999)

    def test_divisible_final_keeps_round_trip(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            window.quantity_spin.setValue(4)
            window.final_spin.setValue(120.00)
            self.assertEqual(round(window.refund_spin.value(), 2), 30.00)
            self.assertEqual(round(window.final_spin.value(), 2), 120.00)
            self.assertNotIn("差", window.line_preview.text())

    def test_quantity_change_recomputes_final(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            window.quantity_spin.setValue(2)
            window.refund_spin.setValue(18.20)
            self.assertEqual(round(window.final_spin.value(), 2), 36.40)
            window.quantity_spin.setValue(3)
            self.assertEqual(round(window.final_spin.value(), 2), 54.60)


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

    def test_button_reports_consistency(self):
        from PySide6.QtWidgets import QMessageBox
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "ui.db")
            db.create_record("2026-10-08", "钱条", "", "甲",
                             [line("doppler", 2, 10000, 3000)])
            window = self._window(temp, db)
            captured = {}
            original = QMessageBox.information
            QMessageBox.information = staticmethod(
                lambda parent, title, text: captured.update(title=title, text=text))
            try:
                window.verify_button.click()
            finally:
                QMessageBox.information = original
            self.assertEqual(captured.get("title"), "账目自检")
            self.assertIn("一致", captured.get("text", ""))
            self.assertIn("60.00", captured.get("text", ""))

    def test_button_flags_inconsistency(self):
        from PySide6.QtWidgets import QMessageBox
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "ui.db")
            record_id = db.create_record("2026-10-08", "钱条", "", "甲",
                                         [line("doppler", 2, 10000, 3000)])
            with db.session() as conn:
                conn.execute("UPDATE records SET total_cents = 1 WHERE id=?", (record_id,))
            window = self._window(temp, db)
            captured = {}
            original = QMessageBox.warning
            QMessageBox.warning = staticmethod(
                lambda parent, title, text: captured.update(title=title, text=text))
            try:
                window.verify_button.click()
            finally:
                QMessageBox.warning = original
            self.assertIn("不一致", captured.get("text", ""))
            self.assertIn(f"记录 #{record_id}", captured.get("text", ""))


if __name__ == "__main__":
    unittest.main()
