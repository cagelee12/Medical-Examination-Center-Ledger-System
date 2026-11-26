# -*- coding: utf-8 -*-
"""真实规模数据下的性能验证：查询、统计、Excel 导出、UI 离屏加载。"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger.database import Database
from ledger.exporter import export_excel

DB = Path(__file__).resolve().parents[1] / "artifacts" / "import-test.db"
OUT = Path(__file__).resolve().parents[1] / "artifacts" / "import-roundtrip.xlsx"


def main():
    assert DB.exists(), f"测试库不存在：{DB}（先运行 tools/import_excel.py）"
    db = Database(DB)

    t0 = time.perf_counter()
    rows = db.list_records()
    t_list = time.perf_counter() - t0
    print(f"list_records()：{len(rows)} 条，{t_list:.3f}s")

    t0 = time.perf_counter()
    rows_kw = db.list_records(keyword="张")
    t_kw = time.perf_counter() - t0
    print(f"list_records(keyword='张')：{len(rows_kw)} 条，{t_kw:.3f}s")

    t0 = time.perf_counter()
    stats = db.stats_by_item()
    t_item = time.perf_counter() - t0
    print(f"stats_by_item()：{len(stats)} 个项目，{t_item:.3f}s，Top3:",
          [(s['item_name'], s['total_refund_cents']) for s in stats[:3]])

    t0 = time.perf_counter()
    months = db.stats_by_month()
    t_month = time.perf_counter() - t0
    print(f"stats_by_month()：{len(months)} 个月，{t_month:.3f}s")

    t0 = time.perf_counter()
    details = db.stats_item_details("lab")
    t_detail = time.perf_counter() - t0
    print(f"stats_item_details('lab')：{len(details)} 条，{t_detail:.3f}s")

    t0 = time.perf_counter()
    totals = db.stats_totals(start_date="2026-08-01", end_date="2026-08-31")
    t_total = time.perf_counter() - t0
    print(f"stats_totals(8月)：{t_total:.3f}s ->", totals)

    t0 = time.perf_counter()
    rec = db.get_record(rows[0]["id"])
    t_get = time.perf_counter() - t0
    print(f"get_record()：{t_get:.4f}s，项目 {len(rec['items'])} 条")

    # get_record x 全量（导出内部就是这么遍历的）
    t0 = time.perf_counter()
    for r in rows:
        db.get_record(r["id"])
    t_all = time.perf_counter() - t0
    print(f"get_record() x {len(rows)}：{t_all:.3f}s")

    t0 = time.perf_counter()
    export_excel(db, OUT)
    t_export = time.perf_counter() - t0
    size = OUT.stat().st_size / 1024
    print(f"export_excel()：{t_export:.2f}s，{size:.0f} KB -> {OUT}")


if __name__ == "__main__":
    main()
