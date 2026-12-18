# -*- coding: utf-8 -*-
"""2026-12-18 审查清单逐条修复的回归测试（一次只加一条）。"""
import os
import tempfile
import unittest

import openpyxl

from ledger.database import Database
from ledger.importer import import_workbook, to_cents


class CommaThousandSeparatorTests(unittest.TestCase):
    def test_comma_not_as_thousands_separator_must_not_be_guessed(self):
        self.assertIsNone(to_cents("12,5")[0])      # 交给待查，不许猜
        self.assertIsNone(to_cents("1,2")[0])
        self.assertIsNone(to_cents("1,23,4")[0])
        self.assertEqual(to_cents("1,234.56")[0], 123456)   # 严格千分位仍要认


class UnparsableAmountColumnTests(unittest.TestCase):
    def test_unparsable_amount_cell_must_not_fall_back_to_price(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "p13.db"))
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "钱条"
            ws.append(["日期", "姓名", "金额", "眼底检查", "折后"])
            ws.append(["8.23", "测试", "一百", 50, 12.5])
            path = os.path.join(tmp, "p13.xlsx")
            wb.save(path)
            reports, _ = import_workbook(db, path, year=2026)
            report = reports[0]
            rec = db.list_records(channel="钱条")[0]
            self.assertTrue([i for i in report.issues if i["code"] == "AMOUNT_MISSING"])
            self.assertEqual(rec["check_status"], "pending")
            self.assertNotEqual(rec["real_cents"], 5000)


class RejectedRowsOrphanItemTests(unittest.TestCase):
    def test_all_rows_rejected_leaves_no_orphan_item(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "p22.db"))
            before = len(db.get_items())
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "钱条"
            ws.append(["日期", "姓名", "金额", "崭新项目X 原价", "折后"])
            ws.append(["8.2", None, 70, 50, 0])
            path = os.path.join(tmp, "p22.xlsx")
            wb.save(path)
            reports, _ = import_workbook(db, path, year=2026)
            report = reports[0]
            self.assertEqual(len(db.get_items()), before)
            self.assertNotEqual(report.status, "PASS")


if __name__ == "__main__":
    unittest.main()
