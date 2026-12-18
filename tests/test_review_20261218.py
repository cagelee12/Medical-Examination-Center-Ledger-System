# -*- coding: utf-8 -*-
"""2026-12-18 审查清单逐条修复的回归测试（一次只加一条）。"""
import os
import tempfile
import unittest

import openpyxl

from ledger.database import Database
from ledger.exporter import export_excel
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
            self.assertEqual(rec["real_cents"], 0)
            self.assertNotEqual(rec["real_cents"], 5000)

    def test_pending_record_has_pending_mark_in_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "p13e.db"))
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "钱条"
            ws.append(["日期", "姓名", "金额", "眼底检查", "折后"])
            ws.append(["8.23", "测试", "一百", 50, 12.5])
            path = os.path.join(tmp, "p13e.xlsx")
            wb.save(path)
            import_workbook(db, path, year=2026)
            out = os.path.join(tmp, "out.xlsx")
            export_excel(db, out)
            book = openpyxl.load_workbook(out)
            sheet = book["钱条"]
            heads = [cell.value for cell in sheet[1]]
            name_col = heads.index("姓名") + 1
            amount_col = heads.index("金额") + 1
            target = next(r for r in range(2, sheet.max_row + 1)
                          if sheet.cell(r, name_col).value == "测试")
            comment = sheet.cell(target, amount_col).comment
            self.assertIsNotNone(comment)
            self.assertIn("待查", comment.text)


class ReimportDuplicateGuardTests(unittest.TestCase):
    @staticmethod
    def _book(tmp, filename, rows):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "钱条"
        ws.append(["日期", "姓名", "金额", "眼科检查", "折后"])
        for row in rows:
            ws.append(row)
        path = os.path.join(tmp, filename)
        wb.save(path)
        return path

    def test_same_name_different_total_reimport_is_booked_and_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "p12a.db"))
            import_workbook(db, self._book(tmp, "a.xlsx", [["8.21", "张三", 100, 50, 30]]),
                            year=2026, dedupe=True)
            reports, _ = import_workbook(
                db, self._book(tmp, "b.xlsx", [["8.21", "张三", 100, 50, 40]]),
                year=2026, dedupe=True)
            recs = db.list_records(channel="钱条")
            self.assertEqual(len(recs), 2)          # 钱不能丢：照常入账
            new_rec = [r for r in recs if r["total_cents"] == 4000][0]
            self.assertEqual(new_rec["check_status"], "pending")
            self.assertIn("DUP_ROW", [i["code"] for i in reports[0].issues])

    def test_reimport_after_fixing_amount_is_booked_and_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "p14.db"))
            import_workbook(db, self._book(tmp, "a.xlsx", [["8.21", "张三", 100, 50, 30]]),
                            year=2026, dedupe=True)
            reports, _ = import_workbook(
                db, self._book(tmp, "b.xlsx", [["8.21", "张三", 120, 50, 30]]),
                year=2026, dedupe=True)
            recs = db.list_records(channel="钱条")
            self.assertEqual(len(recs), 2)
            new_recs = [r for r in recs if r["real_cents"] == 12000]
            self.assertEqual(len(new_recs), 1)
            self.assertEqual(new_recs[0]["check_status"], "pending")
            self.assertIn("DUP_ROW", [i["code"] for i in reports[0].issues])

    def test_same_day_same_amount_different_names_are_all_booked(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(os.path.join(tmp, "p12b.db"))
            import_workbook(db, self._book(tmp, "one.xlsx", [["8.1", "张三", 80, 50, 30]]),
                            year=2026, dedupe=True)
            names = ["张三", "李四", "王五", "赵六", "钱七"]
            import_workbook(
                db, self._book(tmp, "five.xlsx", [["8.1", n, 80, 50, 30] for n in names]),
                year=2026, dedupe=True)
            recs = db.list_records(channel="钱条")
            self.assertEqual(len(recs), 5)          # 不吞人
            self.assertEqual(sum(r["real_cents"] for r in recs), 40000)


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
