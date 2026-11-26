# -*- coding: utf-8 -*-
"""金额类处理规则测试：不得跳过、自动计算、合计/重复识别、恒等式、差额阈值。"""
import os
import tempfile
import unittest

import openpyxl

from ledger import money_guard as mg
from ledger.database import Database
from ledger.importer import import_workbook


def build(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "钱条"
    ws.append(["日期", "姓名", "金额", "化验原价", "折后", "彩超原价", "折后"])
    ws.append(["8.1", "张三", 0, 32.1, 25.68, None, None])
    ws.append(["8.2", "李四", 0, 32.1, 25.68, None, None])
    ws.append(["8.2", "李四", 0, 32.1, 25.68, None, None])       # 完全重复
    ws.append([None, "合计", 0, 64.2, 51.36, None, None])         # 合计行
    ws.append(["8.3", "王五", 55.9, None, None, None, None])      # 有金额无项目
    ws.append(["8.5", "赵六", 0, 100, 150, None, None])           # 返款>收费
    ws.append(["8.6", "孙七", 0, 50, None, None, None])           # 有单价缺金额
    ws.append(["2026.9.4", "周八", 0, 32.1, 25.68, None, None])   # 带年份日期
    wb.save(path)
    return path


class MoneyProcessingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "m.db"))
        self.xlsx = build(os.path.join(self.tmp.name, "m.xlsx"))
        reports, _ = import_workbook(self.db, self.xlsx, year=2026)
        self.rep = reports[0]

    def tearDown(self):
        self.tmp.cleanup()

    def test_money_rows_are_never_silently_dropped(self):
        # 8 行数据行：全部要么入账（采纳/待查），要么作为非业务行逐笔剔除
        self.assertEqual(self.rep.rows_total, 8)
        self.assertEqual(self.rep.rows_accepted + self.rep.rows_pending
                         + self.rep.rows_rejected, 8)
        self.assertEqual(len(self.db.list_records(channel="钱条")),
                         self.rep.rows_accepted + self.rep.rows_pending)

    def test_total_row_and_duplicate_row_rejected(self):
        self.assertEqual(self.rep.rows_total_line, 1)
        self.assertEqual(self.rep.rows_duplicate, 1)
        codes = [it["code"] for it in self.rep.issues]
        self.assertIn("TOTAL_ROW", codes)
        self.assertIn("DUP_ROW", codes)

    def test_total_row_by_running_sum(self):
        """没写"合计"两个字，但金额等于上方各行之和，同样要识别出来。"""
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "钱条"
        ws.append(["日期", "姓名", "金额", "化验原价", "折后"])
        ws.append(["8.1", "张三", 0, 32.1, 25.68])
        ws.append(["8.2", "李四", 0, 32.1, 25.68])
        ws.append([None, None, 0, 64.2, 51.36])   # 姓名与日期皆空，金额 = 25.68 + 25.68
        path = os.path.join(self.tmp.name, "sum.xlsx")
        wb.save(path)
        db = Database(os.path.join(self.tmp.name, "s.db"))
        reports, _ = import_workbook(db, path, year=2026)
        self.assertEqual(reports[0].rows_total_line, 1)
        self.assertEqual(reports[0].rows_imported, 2)

    def test_amount_without_item_goes_to_unclassified(self):
        rows = self.db.list_records(channel="钱条")
        wang = [r for r in rows if r["name"] == "王五"][0]
        rec = self.db.get_record(wang["id"])
        self.assertEqual(rec["items"][0]["item_name"], "未分类")
        self.assertEqual(rec["total_cents"], 5590)
        self.assertEqual(rec["check_status"], "pending")

    def test_final_above_price_is_info_not_pending(self):
        """v1.12：折后是给科室的诊断费，按个人折扣而定，折后大于原价只留痕不挂待查。"""
        rows = {r["name"]: r for r in self.db.list_records(channel="钱条")}
        self.assertEqual(rows["赵六"]["check_status"], "ok")
        self.assertEqual(rows["赵六"]["total_cents"], 15000)
        # 张三干净，判为已采纳
        self.assertEqual(rows["张三"]["check_status"], "ok")

    def test_year_prefixed_date_parsed(self):
        rows = {r["name"]: r for r in self.db.list_records(channel="钱条")}
        self.assertEqual(rows["周八"]["record_date"], "2026-09-04")
        self.assertEqual(self.rep.rows_skipped_no_date, 0)

    def test_closure_identity(self):
        """恒等式：源表明细 = 采纳 + 待查 + 剔除，残差必须为 0。"""
        self.assertEqual(self.rep.closure_diff_cents, 0)
        self.assertEqual(self.rep.excel_final_sum_cents,
                         self.rep.accepted_cents + self.rep.pending_cents)
        self.assertGreater(self.rep.rejected_cents, 0)

    def test_issues_written_with_row_numbers(self):
        issues = self.db.get_import_issues(batch_id=self.rep.batch_id)
        self.assertTrue(issues)
        dup = [i for i in issues if i["code"] == "DUP_ROW"][0]
        self.assertEqual(dup["row_no"], 4)          # Excel 行号，可直接回源表定位
        self.assertIn('"', dup["raw_json"])

    def test_batch_recorded(self):
        batches = self.db.get_import_batches()
        self.assertEqual(batches[0]["sheet"], "钱条")
        self.assertEqual(batches[0]["rows_total"], 8)
        self.assertEqual(batches[0]["status"], "NEEDS_REVIEW")

    def test_resolve_issue(self):
        issues = self.db.get_import_issues(batch_id=self.rep.batch_id)
        self.db.resolve_import_issue(issues[0]["id"], "已核收银日结", operator="管理员")
        left = self.db.get_import_issues(batch_id=self.rep.batch_id)
        self.assertEqual(len(left), len(issues) - 1)


class ReconcileTests(unittest.TestCase):
    def test_exact_match(self):
        rec = mg.reconcile(100000, 100000)
        self.assertEqual(rec.status, mg.PASS)

    def test_within_tolerance(self):
        rec = mg.reconcile(1000000, 999950)   # 差 0.5 元，绝对容差 1 元
        self.assertEqual(rec.status, mg.WARN)

    def test_over_tolerance_blocks(self):
        rec = mg.reconcile(1000000, 800000)   # 差 2000 元
        self.assertEqual(rec.status, mg.FAIL)
        self.assertIn("明细小于总额", rec.reason)

    def test_detail_greater_than_control(self):
        rec = mg.reconcile(100000, 120000)
        self.assertEqual(rec.status, mg.FAIL)
        self.assertIn("重复计入", rec.reason)

    def test_money_chain(self):
        self.assertEqual(mg.money_chain(3, 2600, 1820), (7800, 5460))


class FieldClassTests(unittest.TestCase):
    def test_amount_fields_are_money(self):
        for name in ("quantity", "unit_price_cents",
                     "final_amount_cents", "total_cents"):
            self.assertEqual(mg.FIELD_CLASS[name][0], "MONEY", name)

    def test_name_is_dimension(self):
        self.assertEqual(mg.FIELD_CLASS["name"][0], "DIMENSION")
        self.assertEqual(mg.FIELD_CLASS["record_date"][0], "KEY")

    def test_check_amount_flags(self):
        issues = mg.check_amount(10000, 15000, 100, 150)
        self.assertEqual([i.code for i in issues], ["FINAL_GT_PRICE"])
        self.assertEqual(issues[0].severity, mg.INFO)
        issues = mg.check_amount(None, 15000, None, 150)
        self.assertEqual([i.code for i in issues], ["PRICE_MISSING"])
        issues = mg.check_amount(None, None, None, "33. 9")
        self.assertIn("NON_NUMERIC", [i.code for i in issues])

    def test_final_consistency(self):
        self.assertEqual(mg.check_final_consistency(3, 1820, 5460), [])
        bad = mg.check_final_consistency(3, 1820, 5000)
        self.assertEqual(bad[0].code, "FINAL_MISMATCH")


class DedupeTests(unittest.TestCase):
    """逐行判重：跨月连续表只入新增行，重复导入不翻倍。"""

    def _book(self, name, rows):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "钱条"
        ws.append(["日期", "姓名", "金额", "化验原价", "折后"])
        for row in rows:
            ws.append(row)
        path = os.path.join(self.tmp.name, name)
        wb.save(path)
        return path

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "d.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_second_import_adds_nothing(self):
        path = self._book("a.xlsx", [["8.1", "张三", 0, 100, 25.68],
                                     ["8.2", "李四", 0, 100, 25.68]])
        import_workbook(self.db, path, year=2026, dedupe=True)
        reports, _ = import_workbook(self.db, path, year=2026, dedupe=True)
        self.assertEqual(reports[0].rows_skipped_duplicate, 2)
        self.assertEqual(len(self.db.list_records()), 2)

    def test_cross_month_table_only_adds_new_rows(self):
        sep = self._book("sep.xlsx", [["9.4", "张三", 0, 100, 25.68],
                                      ["9.5", "李四", 0, 100, 25.68]])
        import_workbook(self.db, sep, year=2026, dedupe=True)
        # 10 月的表是从 9 月连续记下来的：前两行已存在，只有第三行是新的
        oct_ = self._book("oct.xlsx", [["9.4", "张三", 0, 100, 25.68],
                                       ["9.5", "李四", 0, 100, 25.68],
                                       ["10.8", "王五", 0, 200, 60]])
        reports, _ = import_workbook(self.db, oct_, year=2026, dedupe=True)
        self.assertEqual(reports[0].rows_skipped_duplicate, 2)
        self.assertEqual(reports[0].rows_imported, 1)
        self.assertEqual(len(self.db.list_records()), 3)
        names = {r["name"] for r in self.db.list_records()}
        self.assertEqual(names, {"张三", "李四", "王五"})


if __name__ == "__main__":
    unittest.main()
