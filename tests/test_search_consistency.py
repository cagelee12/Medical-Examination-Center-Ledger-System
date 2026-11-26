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

    def test_stats_final_matches_query(self):
        """折后也要对得上：无明细的账不能在这里变成 0。"""
        stats = self.db.stats_charge_overview("2026-11-19", "2026-11-19")
        self.assertEqual(stats["totals"]["final_cents"],
                         sum(r["total_cents"] for r in self.db.list_records()),
                         "统计页折后合计必须等于查询页逐单折后之和")
        month_total = sum(m["final_cents"] for m in stats["months"])
        self.assertEqual(month_total, stats["totals"]["final_cents"],
                         "按月表折后相加要等于顶部折后")

    def test_self_check_totals_match_stats_page(self):
        """五口径自检的 stats_totals 必须和统计页同一套数。"""
        stats = self.db.stats_charge_overview("2026-11-19", "2026-11-19")
        totals = self.db.stats_totals("2026-11-19", "2026-11-19")
        self.assertEqual(totals["record_count"], stats["totals"]["record_count"],
                         "自检笔数不能比界面少")
        self.assertEqual(totals["total_refund_cents"], stats["totals"]["final_cents"],
                         "自检折后不能比界面少")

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


class ItemlessStatsTests(unittest.TestCase):
    """无明细账在"项目维度"也要有归属，否则自检与统计卡片对不上（2026-11-20 审查）。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "x.db")
        self.db.create_record("2026-11-20", "禾连", "Alpha", "正常人", [line()],
                              operator="乙")
        with self.db.session() as conn:
            conn.execute(
                "INSERT INTO records(record_date, channel, unit, name, total_cents, "
                "charge_cents, package_name, created_at, updated_at, created_by, updated_by) "
                "VALUES ('2026-11-20','禾连','Alpha','无明细',4700,4700,'',?,?,'乙','乙')",
                ("2026-11-20T10:00:00", "2026-11-20T10:00:00"))

    def tearDown(self):
        self._temp.cleanup()

    def test_item_rows_sum_equals_totals(self):
        """统计卡片：表格行加总要等于卡片合计。"""
        st = self.db.stats_charge_overview("2026-11-20", "2026-11-20")
        self.assertEqual(sum(x["final_cents"] for x in st["items"]),
                         st["totals"]["final_cents"],
                         "各项目折后之和必须等于总折后")
        names = [x["item_name"] for x in st["items"]]
        self.assertIn("未分类（无明细）", names, "无明细账要单独成行")

    def test_stats_by_item_matches_book_total(self):
        """自检的按项目汇总之和不能比账面少。"""
        book_total = sum(r["total_cents"] for r in self.db.list_records())
        by_item = sum(x["total_refund_cents"] for x in self.db.stats_by_item(
            "2026-11-20", "2026-11-20"))
        self.assertEqual(by_item, book_total, "stats_by_item 少算了无明细账")

    def test_check_books_has_no_item_sum_mismatch(self):
        from ledger.books import check_books
        book = check_books(self.db)
        codes = [f.code for f in book.findings]
        self.assertNotIn("ITEM_SUM_MISMATCH", codes, "自检不该再误报按项目汇总不一致")


class NegativeAmountTests(unittest.TestCase):
    """负数实收必须显式拦下，不能靠亏钱守卫兜底（allow_loss=True 会放行）。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "n.db")

    def tearDown(self):
        self._temp.cleanup()

    def test_negative_package_price_blocked(self):
        with self.assertRaises(ValueError):
            self.db.create_record("2026-11-20", "禾连", "A", "x", [line()],
                                  operator="乙", charge_cents=-5000, allow_loss=True)

    def test_negative_line_charge_blocked(self):
        with self.assertRaises(ValueError):
            self.db.create_record("2026-11-20", "禾连", "A", "y",
                                  [{**line(), "charge_cents": -5000}],
                                  operator="乙", allow_loss=True)

    def test_negative_record_charge_on_update_blocked(self):
        """记录级（打包价）传负数要拦。"""
        rid = self.db.create_record("2026-11-20", "禾连", "A", "z", [line()],
                                    operator="乙", charge_cents=8000)
        rec = self.db.get_record(rid)
        with self.assertRaises(ValueError):
            self.db.update_record(rid, "2026-11-20", "禾连", "A", "z",
                                  [dict(i, code=i["item_code"]) for i in rec["items"]],
                                  operator="乙", deleted_ids=[], charge_cents=-100,
                                  allow_loss=True)

    def test_negative_line_charge_on_update_blocked(self):
        """编辑已有账时，items 里某一行的实收为负 —— 走的是 UPDATE 明细，不是 insert。"""
        rid = self.db.create_record("2026-11-20", "禾连", "A", "u", [line()],
                                    operator="乙", charge_cents=8000)
        rec = self.db.get_record(rid)
        items = [dict(i, code=i["item_code"]) for i in rec["items"]]
        items[0]["charge_cents"] = -5000
        with self.assertRaises(ValueError):
            self.db.update_record(rid, "2026-11-20", "禾连", "A", "u", items,
                                  operator="乙", deleted_ids=[], allow_loss=True)
        self.assertEqual(self.db.get_record(rid)["items"][0]["charge_cents"], None,
                         "被拦后不能留下负数")

    def test_negative_line_charge_on_new_row_in_update_blocked(self):
        """改一行、同时新增一行：新增行走的是 INSERT 分支，1.16.12 漏挡的就是这条路。"""
        rid = self.db.create_record("2026-11-20", "禾连", "A", "mix", [line(), line("lab", 11300, 2600)],
                                    operator="乙", charge_cents=30000)
        rec = self.db.get_record(rid)
        items = [dict(i, code=i["item_code"]) for i in rec["items"]]
        items[0]["unit_price_cents"] = 4800
        items.append({"code": "chest", "quantity": 1, "unit_price_cents": 4700,
                      "final_amount_cents": 800, "charge_cents": -300})
        with self.assertRaises(ValueError):
            self.db.update_record(rid, "2026-11-20", "禾连", "A", "mix", items,
                                  operator="乙", deleted_ids=[], charge_cents=30000,
                                  allow_loss=True)
        charges = [i["charge_cents"] for i in self.db.get_record(rid)["items"]]
        self.assertNotIn(-300, charges, "被拦后不能留下负数行")

    def test_negative_line_charge_on_append_blocked(self):
        """补录时 updated_items 里某一行的实收为负。"""
        rid = self.db.create_record("2026-11-20", "禾连", "A", "a", [line()],
                                    operator="乙", charge_cents=8000)
        item = self.db.get_record(rid)["items"][0]
        with self.assertRaises(ValueError):
            self.db.append_record_items(
                rid,
                updated_items=[{"id": item["id"], "code": "chest", "quantity": 1,
                                "unit_price_cents": 4700, "final_amount_cents": 800,
                                "charge_cents": -5000}],
                actor={"id": 1, "name": "李刻勤", "is_admin": True})
        self.assertIsNone(self.db.get_record(rid)["items"][0]["charge_cents"])

    def test_zero_is_allowed(self):
        """0 元（免费项目）是合法的，不能被误拦。"""
        rid = self.db.create_record("2026-11-20", "禾连", "A", "免费",
                                    [{**line(), "charge_cents": 0, "final_amount_cents": 0}],
                                    operator="乙")
        self.assertEqual(self.db.get_record(rid)["items"][0]["charge_cents"], 0)


class DeleteAllItemsGuardTests(unittest.TestCase):
    """明细不能被删光，否则留下 0 元空账（导出再导入还会被补一条「未分类」）。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "d.db")

    def tearDown(self):
        self._temp.cleanup()

    def _mk(self):
        return self.db.create_record("2026-11-19", "禾连", "C", "测试",
                                     [line()], operator="李刻勤")

    def test_delete_last_line_is_blocked(self):
        rid = self._mk()
        item_id = self.db.get_record(rid)["items"][0]["id"]
        with self.assertRaises(ValueError):
            self.db.append_record_items(
                rid, deleted_ids=[item_id],
                actor={"id": 1, "name": "李刻勤", "is_admin": True})
        self.assertEqual(len(self.db.get_record(rid)["items"]), 1, "被拦后明细要回滚回来")

    def test_delete_all_but_add_one_is_allowed(self):
        rid = self._mk()
        item_id = self.db.get_record(rid)["items"][0]["id"]
        self.db.append_record_items(
            rid, new_items=[line("lab", 11300, 2600)], deleted_ids=[item_id],
            actor={"id": 1, "name": "李刻勤", "is_admin": True})
        codes = [i["item_code"] for i in self.db.get_record(rid)["items"]]
        self.assertEqual(codes, ["lab"], "换成另一个项目应当允许")

    def test_partial_delete_still_works(self):
        rid = self.db.create_record("2026-11-19", "禾连", "C", "两行",
                                    [line(), line("lab", 11300, 2600)], operator="李刻勤")
        items = self.db.get_record(rid)["items"]
        self.db.append_record_items(
            rid, deleted_ids=[items[0]["id"]],
            actor={"id": 1, "name": "李刻勤", "is_admin": True})
        self.assertEqual(len(self.db.get_record(rid)["items"]), 1)


if __name__ == "__main__":
    unittest.main()
