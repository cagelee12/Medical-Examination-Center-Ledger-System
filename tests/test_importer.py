# -*- coding: utf-8 -*-
"""导入器单元测试：用合成工作簿覆盖真实数据中发现的各种脏形态。"""
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger.database import Database
from ledger.exporter import export_excel
from ledger.importer import (
    _maybe_backjump,
    import_workbook,
    parse_date_cell,
    to_cents,
    to_decimal,
)


def build_workbook(path):
    """合成一个含各种脏数据的台账工作簿。"""
    wb = openpyxl.Workbook()

    # ---- 钱条布局（无单位列）：日期/姓名/金额 + 普 + 项目对 ----
    ws = wb.active
    ws.title = "钱条"
    headers = ["日期", "姓名", "金额", "普", "眼底检查", "折后", "化验原价", "折后",
               "血库原价", "折扣", "2楼多普勒", "折后", "256层CT", "折后"]
    ws.append(headers)
    # 1) 正常行：日期带编号前缀
    ws.append(["8.1B53173-1", "张三", 100, 3, 26, 18.2, 32.1, 25.68, None, None, None, None, None, None])
    # 2) 日期留空：沿用上一行（合并单元格形态）
    ws.append([None, "李四", 50, 8, None, None, None, None, None, None, None, None, None, None])
    # 3) 日期是数字 8.10 被 Excel 存成 8.1：前一行 8.9 之后回跳
    ws.append([8.9, "王五", 60, 3, None, None, None, None, None, None, None, None, None, None])
    ws.append([8.1, "赵六", 60, 3, None, None, 66.7, 46.69, None, None, None, None, None, None])
    # 4) 数字存成文本 + 分位以下零头
    ws.append(["8.15", "孙七", 70, None, None, None, "135", "94.5", None, None, None, None, 126.72, 12.672])
    # 5) 血库"折扣"列填了真比例 0.3
    ws.append(["8.16", "周八", 80, None, None, None, None, None, 100, 0.3, None, None, None, None])
    # 6) 只有金额没有项目：应跳过
    ws.append(["8.17", "驾驶证*3", 70, None, None, None, None, None, None, None, None, None, None, None])
    # 7) 姓名为空：沿用上一行
    ws.append(["8.18", None, 90, None, None, None, 100, 70, None, None, None, None, None, None])
    # 8) 整行空白：忽略
    ws.append([None] * 14)

    # ---- 单位刷卡布局（有单位列） ----
    ws2 = wb.create_sheet("单位刷卡")
    ws2.append(["日期", "单位", "姓名", "金额", "普检", "眼底检查", "折后",
                "化验原价", "折后", "病理原价", "折扣", "肛门镜", "折后"])
    ws2.append(["8.2A001-1", " 598套餐-男A ", "梁九", 0, 1, None, None, 308.6, 30.86, None, None, 60, 30])
    ws2.append(["A001-2", None, "陈十", 0, 1, None, None, None, None, 80, 40, None, None])

    # ---- 未知工作表：跳过 ----
    ws3 = wb.create_sheet("汇总")
    ws3.append(["随便", "表头"])
    ws3.append(["a", "b"])

    wb.save(path)
    return path


class ImporterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.xlsx = build_workbook(os.path.join(self.tmp.name, "ledger.xlsx"))
        self.db_path = os.path.join(self.tmp.name, "ledger.db")
        self.db = Database(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_import_full_scenario(self):
        reports, skipped = import_workbook(self.db, self.xlsx, year=2026, operator="测试导入")
        self.assertEqual(skipped, ["汇总"])

        by_sheet = {rep.sheet: rep for rep in reports}
        qt = by_sheet["钱条"]
        # 8 行数据（1 行整行空白不算）：有金额无项目的那行不再丢弃，
        # 金额挂「未分类」入账并标待查 -> 全部 8 行都入账
        self.assertEqual(qt.rows_total, 8)
        self.assertEqual(qt.rows_imported, 8)
        self.assertEqual(qt.rows_skipped_no_item, 0)
        self.assertEqual(qt.rows_pending, 1)
        self.assertEqual(qt.accepted_cents + qt.pending_cents, qt.excel_final_sum_cents)
        self.assertEqual(qt.closure_diff_cents, 0)
        # 日期填充：第 2 行（留空）与第 7 行（姓名空行用 8.17 日期）之外…
        self.assertEqual(qt.date_filled_down, 1)
        # 回跳纠正：8.9 -> 8.1 判定为 8.10
        self.assertEqual(qt.date_backjump_fixed, 1)
        # 文本数字：孙七行的 "135"/"94.5" 两个单元格
        self.assertEqual(qt.string_numbers_coerced, 2)
        # 血库折扣按比例处理
        self.assertEqual(qt.percent_cells, 1)

        dk = by_sheet["单位刷卡"]
        self.assertEqual(dk.rows_imported, 2)

        # 记录级核对
        rows = self.db.list_records(channel="钱条")
        self.assertEqual(len(rows), 8)
        by_name = {r["name"]: r for r in rows}

        # 张三：日期解析出 8.1；普检数量 3；眼底 26/18.2；化验 32.1/25.68
        zhang = by_name["张三"]
        self.assertEqual(zhang["record_date"], "2026-08-01")
        rec = self.db.get_record(zhang["id"])
        items = {i["item_name"]: i for i in rec["items"]}
        self.assertEqual(items["普检"]["quantity"], 3)
        self.assertEqual(items["普检"]["unit_price_cents"], 0)
        self.assertEqual(items["眼底检查"]["unit_price_cents"], 2600)
        # v1.12：折后列的值直接作为明细金额，每份返款不再使用
        self.assertEqual(items["眼底检查"]["final_amount_cents"], 1820)
        self.assertEqual(items["眼底检查"]["refund_cents"], 0)
        self.assertEqual(items["化验"]["final_amount_cents"], 2568)

        # 李四：日期沿用 8.1；姓名沿用（第 7 行 None -> 驾驶证行有名，8.18 行姓名空沿用"驾驶证*3"？不：8.18 行有金额有化验，姓名沿用上一行"驾驶证*3"）
        li = by_name["李四"]
        self.assertEqual(li["record_date"], "2026-08-01")
        self.assertEqual(qt.merged_name_filled, 1)

        # 王五 8.9；赵六 8.1 回跳纠正为 8.10
        self.assertEqual(by_name["王五"]["record_date"], "2026-08-09")
        self.assertEqual(by_name["赵六"]["record_date"], "2026-08-10")

        # 孙七：文本数字 135/94.5；256层CT 分位舍入 12.672 -> 1267 分
        sun = by_name["孙七"]
        rec = self.db.get_record(sun["id"])
        items = {i["item_name"]: i for i in rec["items"]}
        self.assertEqual(items["化验"]["unit_price_cents"], 13500)
        self.assertEqual(items["化验"]["final_amount_cents"], 9450)
        self.assertEqual(items["256CT"]["final_amount_cents"], 1267)

        # 周八：血库 100 元 x 0.3 = 30 元
        zhou = by_name["周八"]
        rec = self.db.get_record(zhou["id"])
        items = {i["item_name"]: i for i in rec["items"]}
        self.assertEqual(items["血库"]["final_amount_cents"], 3000)

        # 8.17 "驾驶证*3" 只有金额 70 元、没有项目：金额挂「未分类」入账并标待查
        # 同名有两条（8.17 / 8.18），按日期取，不能依赖列表顺序
        unclassified = next(r for r in rows
                            if r["name"] == "驾驶证*3" and r["record_date"] == "2026-08-17")
        rec = self.db.get_record(unclassified["id"])
        self.assertEqual(rec["record_date"], "2026-08-17")
        self.assertEqual([i["item_name"] for i in rec["items"]], ["未分类"])
        self.assertEqual(rec["items"][0]["final_amount_cents"], 7000)
        self.assertEqual(rec["check_status"], "pending")
        # 8.18 空姓名行沿用姓名"驾驶证*3"，另成一条
        inherited = [r for r in rows if r["name"] == "驾驶证*3"]
        self.assertEqual(len(inherited), 2)
        self.assertTrue(any(r["record_date"] == "2026-08-18" for r in inherited))

        # 单位刷卡：梁九带单位且去首尾空格；病理/肛门镜均入库
        dk_rows = self.db.list_records(channel="单位刷卡")
        self.assertEqual({r["name"] for r in dk_rows}, {"梁九", "陈十"})
        liang = [r for r in dk_rows if r["name"] == "梁九"][0]
        self.assertEqual(liang["unit"], "598套餐-男A")
        rec = self.db.get_record(liang["id"])
        items = {i["item_name"]: i for i in rec["items"]}
        self.assertEqual(items["化验"]["final_amount_cents"], 3086)
        self.assertEqual(items["肛门镜"]["final_amount_cents"], 3000)
        chen = [r for r in dk_rows if r["name"] == "陈十"][0]
        rec = self.db.get_record(chen["id"])
        items = {i["item_name"]: i for i in rec["items"]}
        # 病理原价 80 / 折扣 40：金额形态
        self.assertEqual(items["病理"]["unit_price_cents"], 8000)
        self.assertEqual(items["病理"]["final_amount_cents"], 4000)

        # 自定义项目自动建档
        names = {i["name"] for i in self.db.get_items()}
        self.assertIn("256CT", names)
        self.assertIn("肛门镜", names)

        # 金额合计与 Excel 折后列逐行核对：
        # 张三: 18.2+25.68=43.88 -> 4388；李四/王五: 0；赵六: 46.69 -> 4669
        # 孙七: 94.5+12.672=107.172 -> 9450+1267=10717；周八: 30 -> 3000
        # 驾驶证*3(8.17 只有金额 70): 7000；8.18 姓名沿用行: 70 -> 7000
        db_sum = sum(r["total_cents"] for r in rows)
        self.assertEqual(db_sum, 4388 + 0 + 0 + 4669 + 10717 + 3000 + 7000 + 7000)

    def test_duplicate_import_blocked_by_cli_only(self):
        # 连续导入两遍会产生重复记录：由 CLI 层提示换库/删库，导入器本身不去重（记录在本测试中固化该行为）
        import_workbook(self.db, self.xlsx, year=2026)
        count1 = len(self.db.list_records())
        import_workbook(self.db, self.xlsx, year=2026)
        count2 = len(self.db.list_records())
        self.assertEqual(count2, count1 * 2)

    def test_export_then_import_roundtrip(self):
        """软件导出的 Excel 必须能再次导入（日期是真正的日期单元格、普检列是数量）。"""
        db = Database(os.path.join(self.tmp.name, "rt-src.db"))
        db.create_record("2026-08-01", "钱条", "", "张三", [
            {"code": "general", "quantity": 8, "unit_price_cents": 0, "refund_cents": 0},
            {"code": "lab", "quantity": 1, "unit_price_cents": 3210, "refund_cents": 2568},
        ])
        db.create_record("2026-08-02", "单位刷卡", "测试单位", "李四", [
            {"code": "general", "quantity": 3, "unit_price_cents": 0, "refund_cents": 0},
        ])
        path = os.path.join(self.tmp.name, "rt.xlsx")
        count = export_excel(db, path)
        self.assertEqual(count, 2)

        db2 = Database(os.path.join(self.tmp.name, "rt-dst.db"))
        reports, skipped = import_workbook(db2, path, year=2026)
        self.assertEqual(skipped, [])
        self.assertEqual(sum(r.rows_imported for r in reports), 2)
        self.assertEqual(sum(r.rows_skipped_no_item for r in reports), 0)
        rows = db2.list_records()
        by_name = {r["name"]: r for r in rows}
        self.assertEqual(by_name["张三"]["record_date"], "2026-08-01")
        self.assertEqual(by_name["李四"]["record_date"], "2026-08-02")
        rec = db2.get_record(by_name["张三"]["id"])
        items = {i["item_name"]: i for i in rec["items"]}
        # 普检数量必须原样保留（导出为数量、导入回数量）
        self.assertEqual(items["普检"]["quantity"], 8)
        self.assertEqual(items["化验"]["final_amount_cents"], 2568)
        rec = db2.get_record(by_name["李四"]["id"])
        self.assertEqual(rec["items"][0]["quantity"], 3)
        self.assertEqual(rec["unit"], "测试单位")

    def test_parsers(self):
        from decimal import Decimal
        self.assertEqual(to_decimal("94.5"), Decimal("94.5"))
        self.assertEqual(to_cents("12.672"), (1267, True, Decimal("-0.2")))
        self.assertEqual(to_cents(12.672), (1267, True, Decimal("-0.2")))
        self.assertEqual(to_cents(None), (None, False, Decimal(0)))
        self.assertEqual(to_cents("abc"), (None, False, Decimal(0)))
        self.assertEqual(parse_date_cell("8.1B53173-1", 2026), date(2026, 8, 1))
        self.assertEqual(parse_date_cell("8.13 B5370-3", 2026), date(2026, 8, 13))
        self.assertEqual(parse_date_cell("8.17暑期特惠*成人女", 2026), date(2026, 8, 17))
        self.assertEqual(parse_date_cell(8.1, 2026), date(2026, 8, 1))
        self.assertIsNone(parse_date_cell("老A50", 2026))
        self.assertIsNone(parse_date_cell(None, 2026))
        # 不存在的日历日期（手误 2.30 / 4.31 / 平年 2.29）按无法识别处理，不能抛异常
        self.assertIsNone(parse_date_cell("2.30", 2026))
        self.assertIsNone(parse_date_cell("4.31", 2026))
        self.assertIsNone(parse_date_cell(4.31, 2026))
        self.assertIsNone(parse_date_cell("2.29", 2026))
        self.assertEqual(parse_date_cell("2.29", 2028), date(2028, 2, 29))
        fixed, ok = _maybe_backjump(date(2026, 8, 9), date(2026, 8, 1))
        self.assertTrue(ok)
        self.assertEqual(fixed, date(2026, 8, 10))
        fixed, ok = _maybe_backjump(date(2026, 8, 19), date(2026, 8, 2))
        self.assertTrue(ok)
        self.assertEqual(fixed, date(2026, 8, 20))
        _, ok = _maybe_backjump(date(2026, 8, 1), date(2026, 8, 1))
        self.assertFalse(ok)
        # 8.5 之后出现 8.1：1*10=10 > 5，纠偏为 8.10
        fixed, ok = _maybe_backjump(date(2026, 8, 5), date(2026, 8, 1))
        self.assertTrue(ok)
        self.assertEqual(fixed, date(2026, 8, 10))

    def test_negative_values_are_kept_as_pending(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "钱条"
        ws.append(["日期", "姓名", "金额", "普", "化验原价", "折后"])
        ws.append(["8.1", "张三", 100, None, -50, 25])
        ws.append(["8.2", "李四", 100, None, 50, -25])
        path = os.path.join(self.tmp.name, "neg.xlsx")
        wb.save(path)
        reports, _ = import_workbook(self.db, path, year=2026)
        rep = reports[0]
        self.assertEqual(rep.rows_total, 2)
        # 负数不再丢弃：金额类不得跳过，入账但标记待查，等人工确认是冲销还是笔误
        self.assertEqual(rep.rows_imported, 2)
        self.assertEqual(rep.rows_pending, 2)
        neg = [it for it in rep.issues if it["code"] == "NEG_AMOUNT"]
        self.assertEqual(len(neg), 2)
        rows = self.db.list_records(channel="钱条")
        self.assertEqual({r["check_status"] for r in rows}, {"pending"})
        self.assertEqual(sum(r["total_cents"] for r in rows), 2500 - 2500)

    def test_missing_sheet_names_skipped(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "不存在的类型"
        ws.append(["日期", "姓名", "金额", "普"])
        ws.append(["8.1", "张三", 100, 3])
        path = os.path.join(self.tmp.name, "nosheet.xlsx")
        wb.save(path)
        reports, skipped = import_workbook(self.db, path, year=2026)
        self.assertEqual(reports, [])
        self.assertEqual(skipped, ["不存在的类型"])
        self.assertEqual(len(self.db.list_records()), 0)

    def test_no_date_at_all_skips_rows(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "钱条"
        ws.append(["日期", "姓名", "金额", "普", "化验原价", "折后"])
        ws.append(["无日期前缀", "张三", 100, None, 32.1, 25.68])
        path = os.path.join(self.tmp.name, "nodate.xlsx")
        wb.save(path)
        reports, _ = import_workbook(self.db, path, year=2026)
        rep = reports[0]
        self.assertEqual(rep.rows_skipped_no_date, 1)
        self.assertEqual(rep.rows_imported, 0)


class ImportClosureAndRejectTests(unittest.TestCase):
    """审查 2026-12-16 修复：非法日期不中断导入、被拒行金额入账、闭合残差独立累计。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "closure.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def _workbook(self, rows, name="closure.xlsx"):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "钱条"
        ws.append(["日期", "姓名", "金额", "普", "化验原价", "折后"])
        for row in rows:
            ws.append(row)
        path = os.path.join(self.tmp.name, name)
        wb.save(path)
        return path

    def test_invalid_calendar_date_falls_back_to_previous_date(self):
        path = self._workbook([
            ["8.1", "张三", 100, None, 32.1, 25.68],
            ["4.31", "李四", 100, None, 32.1, 25.68],
        ])
        reports, _ = import_workbook(self.db, path, year=2026)
        rep = reports[0]
        self.assertEqual(rep.rows_imported, 2)
        self.assertEqual(rep.date_filled_down, 1)
        self.assertEqual(sorted(r["record_date"] for r in self.db.list_records(channel="钱条")),
                         ["2026-08-01", "2026-08-01"])

    def test_invalid_calendar_date_first_row_rejected_not_crash(self):
        path = self._workbook([["2.30", "张三", 100, None, 32.1, 25.68]])
        reports, _ = import_workbook(self.db, path, year=2026)
        rep = reports[0]
        self.assertEqual(rep.rows_skipped_no_date, 1)
        self.assertEqual(rep.rows_imported, 0)

    def test_rejected_no_date_row_keeps_amount_in_reject_stats_and_issue(self):
        path = self._workbook([["无日期", "张三", 100, 3, 32.1, 25.68]])
        reports, _ = import_workbook(self.db, path, year=2026)
        rep = reports[0]
        self.assertEqual(rep.rows_skipped_no_date, 1)
        self.assertEqual(rep.rejected_cents, 10000)
        self.assertEqual(rep.source_detail_cents, 10000)
        self.assertEqual(rep.closure_diff_cents, 0)
        issue = [i for i in rep.issues if i["code"] == "NO_DATE"][0]
        self.assertEqual(issue["amount_cents"], 10000)

    def test_rejected_no_name_row_keeps_amount_in_reject_stats_and_issue(self):
        path = self._workbook([["8.2", None, 70, None, 32.1, 25.68]])
        reports, _ = import_workbook(self.db, path, year=2026)
        rep = reports[0]
        self.assertEqual(rep.rows_skipped_no_name, 1)
        self.assertEqual(rep.rejected_cents, 7000)
        self.assertEqual(rep.source_detail_cents, 7000)
        self.assertEqual(rep.closure_diff_cents, 0)
        issue = [i for i in rep.issues if i["code"] == "NO_NAME"][0]
        self.assertEqual(issue["amount_cents"], 7000)

    def test_unparseable_nonempty_date_kept_with_bad_date_issue(self):
        """日期格有内容但解析不出（非首行）：沿用上一行的同时必须留痕、挂待查。"""
        path = self._workbook([
            ["8.1", "张三", 100, None, 32.1, 25.68],
            ["A001-2", "李四", 100, None, 32.1, 25.68],
        ])
        reports, _ = import_workbook(self.db, path, year=2026)
        rep = reports[0]
        self.assertEqual(rep.rows_bad_date, 1)
        self.assertEqual(rep.date_filled_down, 1)
        bad = [i for i in rep.issues if i["code"] == "BAD_DATE"]
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0]["row_no"], 3)
        rows = {r["name"]: r for r in self.db.list_records(channel="钱条")}
        self.assertEqual(rows["李四"]["record_date"], "2026-08-01")
        self.assertEqual(rows["李四"]["check_status"], "pending")

    def test_blank_date_only_fills_down_without_bad_date_issue(self):
        """日期格本来就是空（合并单元格）：只算沿用，不报 BAD_DATE。"""
        path = self._workbook([
            ["8.1", "张三", 100, None, 32.1, 25.68],
            [None, "李四", 100, None, 32.1, 25.68],
        ])
        reports, _ = import_workbook(self.db, path, year=2026)
        rep = reports[0]
        self.assertEqual(rep.rows_bad_date, 0)
        self.assertEqual(rep.date_filled_down, 1)
        self.assertEqual([i for i in rep.issues if i["code"] == "BAD_DATE"], [])


if __name__ == "__main__":
    unittest.main()
