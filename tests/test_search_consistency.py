# -*- coding: utf-8 -*-
"""搜索与对账口径专项（2026-11-19 搜索专项审查）。

五个必须同时成立的约束：

1. 关键字能搜到**明细项目名**（"这个月谁做了彩超"）；
2. 查询页、导出、导出文件三者条数一致（以前查询页搜套餐名、导出搜不到）；
3. `%` / `_` 当普通字符，不是通配符（否则一搜就是全库）；
4. 没有明细的记录在导出、统计里也都在（内连接会整条丢掉）；
5. 关键字与类型筛选组合后仍然同口径。
"""

import os
import tempfile
import unittest
from pathlib import Path

from ledger.database import Database

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def line(code="chest", price=4700, final=800):
    return {"code": code, "quantity": 1, "unit_price_cents": price,
            "final_amount_cents": final}


class SearchConsistencyTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "s.db")
        # 两条有明细（一条带套餐名），一条只有金额没有明细
        self.db.create_record("2026-11-19", "单位刷卡", "甲公司", "张三",
                              [line()], operator="李刻勤")
        self.db.create_record("2026-11-19", "单位刷卡", "乙公司", "李四",
                              [line("lab", 11300, 2600)], operator="李刻勤",
                              charge_cents=8000, package_name="健康证")
        with self.db.session() as conn:
            conn.execute(
                "INSERT INTO records(record_date, channel, unit, name, total_cents, "
                "charge_cents, created_at, updated_at, created_by) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                ("2026-11-19", "钱条", "丙公司", "王五", 4700, 4700,
                 "2026-11-19T10:00:00", "2026-11-19T10:00:00", "李刻勤"))

    def tearDown(self):
        self._temp.cleanup()

    def _query(self, keyword="", channel=""):
        return len(self.db.list_records(keyword=keyword, channel=channel))

    def _export_rows(self, keyword="", channel=""):
        return len(self.db.get_records_with_items(keyword=keyword, channel=channel))

    # ---- 1. 项目名 ----
    def test_search_by_item_name(self):
        self.assertEqual(self._query("胸片"), 1, "搜项目名要能命中")
        self.assertEqual(self._export_rows("胸片"), 1, "导出也要同口径")

    def test_search_by_other_item_name(self):
        self.assertEqual(self._query("化验"), 1)
        self.assertEqual(self._export_rows("化验"), 1)

    # ---- 2. 套餐名 ----
    def test_search_by_package_name_both_sides(self):
        self.assertEqual(self._query("健康证"), 1, "查询页能搜套餐名")
        self.assertEqual(self._export_rows("健康证"), 1, "导出必须也能搜到")

    # ---- 3. 通配符转义 ----
    def test_percent_is_literal(self):
        self.assertEqual(self._query("%"), 0, "% 不该被当成通配符")
        self.assertEqual(self._export_rows("%"), 0)

    def test_underscore_is_literal(self):
        self.assertEqual(self._query("_"), 0, "_ 不该匹配任意单字")
        self.assertEqual(self._export_rows("_"), 0)

    def test_percent_inside_text(self):
        """搜「折扣%」这种真实文本时，要找得到含它的记录，而不是全库。"""
        rid = self.db.create_record("2026-11-19", "禾连", "折扣%公司", "赵六",
                                    [line()], operator="李刻勤")
        self.assertEqual(self._query("折扣%"), 1)
        self.assertEqual(self._export_rows("折扣%"), 1)
        self.assertIn(rid, [r["id"] for r in self.db.list_records(keyword="折扣%")])

    # ---- 4. 空明细记录 ----
    def test_empty_detail_record_exported(self):
        """没有明细的账，导出不能少这一条。"""
        self.assertEqual(self._query(), 3)
        self.assertEqual(self._export_rows(), 3, "导出少了空明细那条")

    def test_empty_detail_record_kept_with_keyword(self):
        self.assertEqual(self._export_rows("丙公司"), 1)

    def test_stats_count_matches_query(self):
        stats = self.db.stats_charge_overview("2026-11-19", "2026-11-19")
        self.assertEqual(stats["totals"]["record_count"], self._query(),
                         "统计笔数必须与查询条数同源")
        self.assertEqual(stats["totals"]["charge_cents"],
                         sum(r["real_cents"] for r in self.db.list_records()),
                         "统计实收合计必须与逐单实收之和一致")

    def test_self_check_month_count_includes_empty_record(self):
        """五口径自检用的 stats_by_month 也要算上空明细那一笔。"""
        months = self.db.stats_by_month("2026-11-19", "2026-11-19")
        self.assertEqual(sum(m["record_count"] for m in months), 3)

    # ---- 5. 组合筛选 ----
    def test_keyword_with_channel(self):
        self.assertEqual(self._query("健康证", "单位刷卡"), 1)
        self.assertEqual(self._export_rows("健康证", "单位刷卡"), 1)
        self.assertEqual(self._query("健康证", "钱条"), 0, "类型不符要为空")
        self.assertEqual(self._export_rows("健康证", "钱条"), 0)

    # ---- 导出文件本身 ----
    def test_export_file_rows_equal_query_count(self):
        from openpyxl import load_workbook

        from ledger.exporter import export_excel
        out = Path(self._temp.name) / "x.xlsx"
        export_excel(self.db, out)
        wb = load_workbook(out)
        try:
            rows = sum(wb[n].max_row - 1 for n in wb.sheetnames if wb[n].max_row > 1)
        finally:
            wb.close()
        self.assertEqual(rows, self._query(), "导出文件数据行数要等于查询条数")


if __name__ == "__main__":
    unittest.main()
