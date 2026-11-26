# -*- coding: utf-8 -*-
"""实收口径的四路对拍：任何一条账，四个地方必须算出同一个数。

项目里实收有两条实现路径，这是刻意的：

1. `resolve_charge_cents` / `charge_from_lines`（Python，唯一口径定义）
2. `list_records` 里的 SQL `CASE WHEN ...`（SQL，为了列表页一条查询取完）

SQL 里没法调用 Python 函数，所以三分支被重写了一遍。**只要这两份实现出现分叉，
就会出现「查询页 193、统计页 240、导出 80」这种账**——这正是前台最怕的错。

下面的穷举把「打包价 × 套餐行 × 额外行 × 0 元行 × 数量」的组合都过一遍，
逐分比对四个出口：
    ① list_records.real_cents（SQL）
    ② charge_from_lines（Python 主实现）
    ③ 统计页 stats_charge_overview 的合计（Python 统计口径）
    ④ 导出 Excel「金额」列
"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ledger.database import Database, charge_from_lines
from ledger.exporter import export_excel


def line(code, price, final, qty=1, package=False):
    data = {"code": code, "quantity": qty, "unit_price_cents": price,
            "final_amount_cents": final}
    if package:
        data["from_package"] = True
    return data


# 每个用例：(说明, 打包价, 明细行)
CASES = [
    ("只有套餐行", 8000, [line("chest", 4700, 800, package=True)]),
    ("套餐行 + 一项额外", 8000,
     [line("chest", 4700, 800, package=True), line("lab", 11300, 2600)]),
    ("两行套餐 + 两行额外", 8000,
     [line("general", 0, 0, package=True), line("chest", 4700, 800, package=True),
      line("lab", 11300, 2600), line("ecg", 2500, 300)]),
    ("套餐价为 0 元", 0, [line("chest", 4700, 800, package=True)]),
    ("套餐价 0 + 额外项", 0,
     [line("chest", 4700, 800, package=True), line("lab", 11300, 2600)]),
    ("套餐行标价 0，额外项有价", 8000,
     [line("general", 0, 0, package=True), line("lab", 11300, 2600)]),
    ("没有打包价，全是套餐外", None,
     [line("chest", 4700, 800), line("lab", 11300, 2600)]),
    ("没有打包价，数量 > 1", None, [line("chest", 4700, 800, qty=3)]),
    ("打包价 + 数量 > 1 的额外项", 8000,
     [line("chest", 4700, 800, package=True), line("lab", 11300, 2600, qty=2)]),
    ("历史账：有打包价但一行都没标", 8000,
     [line("chest", 4700, 800), line("lab", 11300, 2600)]),
    ("单价全 0（只记数量）", None, [line("general", 0, 0, qty=2)]),
    ("除不尽的打包价", 7333,
     [line("chest", 4700, 800, package=True), line("lab", 11300, 2600)]),
]


class ChargeSingleSourceTests(unittest.TestCase):
    """一条账，四个出口必须同数。"""

    def _build(self, charge, items):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db = Database(Path(temp.name) / "one.db")
        rid = db.create_record("2026-11-13", "单位刷卡", "单位", "测",
                               [dict(x) for x in items], operator="李刻勤",
                               charge_cents=charge,
                               package_name="套餐" if charge is not None else "",
                               # 用例含"套餐价为 0"，折后必然大于实收；
                               # 本测试只校验四个出口的口径是否一致，不是业务数据
                               allow_loss=True)
        return db, rid, Path(temp.name)

    def test_four_paths_agree(self):
        for title, charge, items in CASES:
            with self.subTest(case=title):
                db, rid, folder = self._build(charge, items)

                record = next(r for r in db.list_records() if r["id"] == rid)
                by_sql = int(record["real_cents"])
                by_python = charge_from_lines(charge, db.get_record(rid)["items"])
                self.assertEqual(by_sql, by_python,
                                 f"{title}：SQL 与主口径分叉")

                stats = db.stats_charge_overview()
                self.assertEqual(stats["totals"]["charge_cents"], by_python,
                                 f"{title}：统计页合计与主口径分叉")

                out = folder / "x.xlsx"
                export_excel(db, out)
                from openpyxl import load_workbook
                wb = load_workbook(out, data_only=True)
                try:
                    sheet = next(s for s in wb.worksheets if s.max_row >= 2)
                    exported = int(round(float(sheet["D2"].value or 0) * 100))
                finally:
                    wb.close()
                self.assertEqual(exported, by_python,
                                 f"{title}：导出金额与主口径分叉")

    def test_sql_and_python_agree_on_mixed_records(self):
        """多条记录混在一起时，统计合计仍然等于逐条口径之和。"""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db = Database(Path(temp.name) / "mix.db")
        expected = 0
        for index, (_title, charge, items) in enumerate(CASES):
            rid = db.create_record(f"2026-11-{index + 1:02d}", "单位刷卡", "单位",
                                   f"人{index}", [dict(x) for x in items],
                                   operator="李刻勤", charge_cents=charge,
                                   package_name="套餐" if charge is not None else "",
                                   allow_loss=True)   # 同上：CASES 含 0 价套餐用例
            expected += charge_from_lines(charge, db.get_record(rid)["items"])

        stats = db.stats_charge_overview()
        self.assertEqual(stats["totals"]["charge_cents"], expected)
        self.assertEqual(sum(r["real_cents"] for r in db.list_records()), expected)


if __name__ == "__main__":
    unittest.main()
