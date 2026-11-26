# -*- coding: utf-8 -*-
"""发版门禁：同一批数据在五个入口必须算出同一本账。

五个入口：
  1. 记录查询页        Database.list_records()
  2. 导出（内存）      Database.get_records_with_items()
  3. 导出文件（xlsx）  exporter.export_excel() 落盘后再读回来
  4. 统计页            Database.stats_charge_overview()
  5. 自检              Database.stats_totals() / stats_by_month() / books.check_books()

判据只有三条，每个入口都要满足：
  · 笔数一样
  · 实收（real_cents / charge_cents）合计一样
  · 折后（total_cents / final_cents）合计一样

为什么要单列一个文件：以往的测试都是「按功能写」，改 A 功能不会跑到 B 功能的断言；
这个文件只认「同一批数据、各处同数」，所以任何一处改口径、漏 LEFT JOIN、
给无明细账补 0，都会在这里立刻变红。发版前先跑它（约 2 秒），再跑全量。
"""
import tempfile
import unittest
from pathlib import Path

import openpyxl

from ledger.books import check_books
from ledger.database import Database
from ledger.exporter import export_excel


class EntryConsistencyTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.db = Database(self.root / "gate.db")
        self.items = {i["name"]: i for i in self.db.get_items()}

    def tearDown(self):
        self._temp.cleanup()

    # ---- 造数：把这几种真实形态都摆上 ----
    def _line(self, name, qty=1, final=None, from_package=None):
        it = self.items[name]
        d = {
            "code": it["code"],
            "name": it["name"],
            "quantity": qty,
            "unit_price_cents": it["price_cents"],
            "final_amount_cents": it["price_cents"] * qty if final is None else final,
        }
        if from_package is not None:
            d["from_package"] = from_package
        return d

    def _seed(self):
        # A：普通一条
        self.db.create_record("2026-11-02", "下午前台", "新郑一中", "张三",
                              [self._line("胸片")], operator="甲")
        # B：套餐价（整单实收 120，明细折后为 0）
        self.db.create_record("2026-11-02", "下午前台", "新郑一中", "李四",
                              [self._line("胸片", final=0), self._line("化验", final=0)],
                              operator="甲", charge_cents=12000, package_name="入职套餐")
        # C：两条明细、其中一条折后为 0
        self.db.create_record("2026-11-10", "钱条", "河医", "王五",
                              [self._line("彩超"), self._line("心电图", final=0)], operator="乙")
        # D：跨月一条（按月表必须分到 10 月）
        self.db.create_record("2026-10-31", "钱条", "河医", "赵六",
                              [self._line("眼底检查")], operator="乙")
        # E：只有金额、没有明细（历史手工改库的典型形态）
        with self.db.session() as conn:
            cur = conn.execute(
                "INSERT INTO records(record_date, channel, unit, name, total_cents, "
                "charge_cents, package_name, created_at, updated_at, created_by, updated_by) "
                "VALUES ('2026-11-20','禾连','Alpha 门诊','无明细',4700,4700,'',?,?,'乙','乙')",
                ("2026-11-19T10:00:00", "2026-11-19T10:00:00"))
            self.itemless_id = cur.lastrowid
        # F：待查一条（金额可疑，但已经入账）
        with self.db.session() as conn:
            cur = conn.execute(
                "INSERT INTO records(record_date, channel, unit, name, total_cents, "
                "charge_cents, package_name, created_at, updated_at, created_by, updated_by, "
                "check_status) VALUES ('2026-11-20','禾连','海港','待查人',3000,NULL,'',?,?,'乙','乙','pending')",
                ("2026-11-19T10:00:00", "2026-11-19T10:00:00"))
            self.pending_id = cur.lastrowid
            conn.execute(
                "INSERT INTO record_items(record_id, item_code, item_name, quantity, "
                "unit_price_cents, refund_cents, final_amount_cents, created_by) "
                "VALUES (?,?,?,1,3000,0,3000,'乙')",
                (self.pending_id, self.items["眼底检查"]["code"], "眼底检查"))

    # ---- 供五个入口共用的一把尺子 ----
    def _page(self, **kw):
        return self.db.list_records(**kw)

    def _read_exported(self, path):
        """读回导出文件：返回 (数据行数, 「金额」列合计分)。"""
        wb = openpyxl.load_workbook(path)
        rows, money = 0, 0
        try:
            for ws in wb.worksheets:
                heads = [c.value for c in ws[1]]
                if "姓名" not in heads:
                    continue
                name_col = heads.index("姓名") + 1
                money_col = heads.index("金额") + 1 if "金额" in heads else None
                for r in range(2, ws.max_row + 1):
                    if ws.cell(r, name_col).value in (None, ""):
                        continue
                    rows += 1
                    if money_col:
                        value = ws.cell(r, money_col).value
                        if isinstance(value, (int, float)):
                            money += int(round(value * 100))
        finally:
            wb.close()
        return rows, money

    def _assert_same_account(self, label, page, overview, totals, by_month, filters=None):
        """五个入口逐一对照，任何一处不同就报出具体差多少。"""
        page_count = len(page)
        page_charge = sum(r["real_cents"] for r in page)
        page_final = sum(r["total_cents"] for r in page)
        export = self.db.get_records_with_items(**(filters or {}))

        self.assertEqual(len(export), page_count,
                         f"{label}｜导出条数 {len(export)} ≠ 查询页 {page_count}")
        self.assertEqual(overview["totals"]["record_count"], page_count,
                         f"{label}｜统计页笔数 {overview['totals']['record_count']} ≠ 查询页 {page_count}")
        self.assertEqual(totals["record_count"], page_count,
                         f"{label}｜自检笔数 {totals['record_count']} ≠ 查询页 {page_count}")
        self.assertEqual(sum(m["record_count"] for m in by_month),
                         sum(m["record_count"] for m in overview["months"]),
                         f"{label}｜按月笔数与统计页按月表不一致")

        self.assertEqual(overview["totals"]["charge_cents"], page_charge,
                         f"{label}｜统计页实收 {overview['totals']['charge_cents']} ≠ 查询页 {page_charge}")
        self.assertEqual(overview["totals"]["final_cents"], page_final,
                         f"{label}｜统计页折后 {overview['totals']['final_cents']} ≠ 查询页 {page_final}")
        self.assertEqual(sum(m["charge_cents"] for m in overview["months"]), page_charge,
                         f"{label}｜统计页按月实收之和 ≠ 查询页实收")
        self.assertEqual(sum(m["final_cents"] for m in overview["months"]), page_final,
                         f"{label}｜统计页按月折后之和 ≠ 查询页折后")

        self.assertEqual(totals["total_refund_cents"], page_final,
                         f"{label}｜自检折后 {totals['total_refund_cents']} ≠ 查询页 {page_final}")
        self.assertEqual(sum(m["total_refund_cents"] for m in by_month), page_final,
                         f"{label}｜自检按月折后之和 {sum(m['total_refund_cents'] for m in by_month)} ≠ 查询页 {page_final}")

        book = check_books(self.db,
                           (filters or {}).get("start_date", ""),
                           (filters or {}).get("end_date", ""),
                           (filters or {}).get("channel", ""))
        self.assertEqual(book.book_cents, page_final,
                         f"{label}｜自检账面合计 {book.book_cents} ≠ 查询页折后 {page_final}")
        for code, got, name in (("STATS_MISMATCH", book.stats_cents, "统计页总汇总"),
                                ("MONTH_SUM_MISMATCH", book.month_sum_cents, "按月汇总之和")):
            self.assertEqual(got, page_final,
                             f"{label}｜{name} {got} ≠ 账面 {page_final}，会触发 {code}")

    # ---- 门禁本体 ----
    def test_full_range_five_entries_agree(self):
        self._seed()
        page = self._page()
        overview = self.db.stats_charge_overview()
        totals = self.db.stats_totals()
        by_month = self.db.stats_by_month()
        self._assert_same_account("全量", page, overview, totals, by_month)

        xlsx = self.root / "all.xlsx"
        returned = export_excel(self.db, xlsx)
        rows, money = self._read_exported(xlsx)
        self.assertEqual(returned, len(page), "导出返回值 ≠ 查询页条数")
        self.assertEqual(rows, len(page), f"导出文件数据行 {rows} ≠ 查询页 {len(page)}")
        self.assertEqual(money, sum(r["real_cents"] for r in page),
                         "导出文件「金额」列合计 ≠ 查询页实收，导出的数不能用")

    def test_itemless_record_keeps_its_money(self):
        """无明细账：五个入口都不能把它当 0（这是 1.16.8 漏掉、1.16.9 才补上的那笔）。"""
        self._seed()
        total = int(self.db.get_record(self.itemless_id)["total_cents"])
        self.assertGreater(total, 0, "造数失败：无明细记录应当有金额")
        page = self._page()
        overview = self.db.stats_charge_overview()
        totals = self.db.stats_totals()
        by_month = self.db.stats_by_month()
        self._assert_same_account("含无明细账", page, overview, totals, by_month)
        # 再单独盯一眼：这一笔必须落在其中
        self.assertIn(total, [r["total_cents"] for r in page])
        self.assertEqual(sum(1 for r in page if r["total_cents"] == total) >= 1, True)

    def test_filtered_range_agrees(self):
        """带日期区间和类型筛选时同样要同数（页面、导出、导出文件三处）。"""
        self._seed()
        start, end = "2026-11-01", "2026-11-30"
        page = self._page(start_date=start, end_date=end)
        overview = self.db.stats_charge_overview(start, end)
        totals = self.db.stats_totals(start, end)
        by_month = self.db.stats_by_month(start, end)
        self._assert_same_account("11 月区间", page, overview, totals, by_month,
                                  {"start_date": start, "end_date": end})

        xlsx = self.root / "nov.xlsx"
        returned = export_excel(self.db, xlsx, start_date=start, end_date=end)
        rows, money = self._read_exported(xlsx)
        self.assertEqual(rows, len(page), f"11 月导出文件行数 {rows} ≠ 查询页 {len(page)}")
        self.assertEqual(returned, len(page))
        self.assertEqual(money, sum(r["real_cents"] for r in page))

        page_cq = self._page(channel="钱条")
        overview_cq = self.db.stats_charge_overview(channel="钱条")
        totals_cq = self.db.stats_totals(channel="钱条")
        by_month_cq = self.db.stats_by_month(channel="钱条")
        self._assert_same_account("类型=钱条", page_cq, overview_cq, totals_cq, by_month_cq,
                                  {"channel": "钱条"})

    def test_keyword_hits_agree_between_page_and_file(self):
        """按项目名/套餐名搜索时，页面条数 = 导出行数，不能出现"页面有、导出空"。"""
        self._seed()
        for keyword, expect in (("彩超", 1), ("胸片", 2), ("入职套餐", 1), ("不存在的项目", 0)):
            page = self._page(keyword=keyword)
            export = self.db.get_records_with_items(keyword=keyword)
            self.assertEqual(len(page), len(export),
                             f"搜「{keyword}」页面 {len(page)} 条、导出 {len(export)} 条，不一致")
            self.assertEqual(len(page), expect, f"搜「{keyword}」应有 {expect} 条")
            xlsx = self.root / f"kw_{len(keyword)}_{expect}.xlsx"
            export_excel(self.db, xlsx, keyword=keyword)
            rows, _ = self._read_exported(xlsx)
            self.assertEqual(rows, len(page), f"搜「{keyword}」导出文件 {rows} 行 ≠ 页面 {len(page)} 条")


if __name__ == "__main__":
    unittest.main()
