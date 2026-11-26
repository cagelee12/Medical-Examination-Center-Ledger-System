# -*- coding: utf-8 -*-
"""账目自检命令行：两条线分开核对。

- **折后（返款）线**：返给检查科室的钱，看明细与各种汇总对不对得上；
- **实收线**：中心实际收到的钱，是跟医院财务对账的主口径，单独一组比对。



    python tools/verify_books.py --db ledger.db --month 2026-10
    python tools/verify_books.py --db ledger.db --start 2026-09-01 --end 2026-09-30
    python tools/verify_books.py --db ledger.db --month 2026-10 --channel 钱条

退出码：0 = 全部对上且没有待查；3 = 存在金额不一致；4 = 金额一致但有待查未清
（可直接用于月度关账前的自动校验）。
"""
import argparse
import calendar
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ledger.books import FAIL, WARN, check_books
from ledger.database import Database, default_database_path


def month_to_range(text):
    year, month = (int(x) for x in text.split("-")[:2])
    return (f"{year:04d}-{month:02d}-01",
            f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}")


def main():
    parser = argparse.ArgumentParser(description="核对账目：明细与汇总是否对得上")
    parser.add_argument("--db", default=str(default_database_path()))
    parser.add_argument("--month", help="整月核对，如 2026-10")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--channel", default="", help="只核对某个台账类型")
    args = parser.parse_args()

    start, end = args.start or "", args.end or ""
    if args.month:
        start, end = month_to_range(args.month)
    if not Path(args.db).exists():
        print(f"数据库不存在：{args.db}")
        return 2

    db = Database(args.db)
    result = check_books(db, start, end, args.channel)

    print(f"库文件：{args.db}")
    print(f"核对区间：{start or '（不限）'} ~ {end or '（不限）'}    "
          f"渠道：{args.channel or '全部'}")
    print(f"记录 {result.record_count} 笔，明细 {result.item_count} 行")
    print("-" * 62)
    print("【折后线】返给检查科室的钱")
    for label, cents in result.totals():
        print(f"  {label:<22}{cents / 100:>16,.2f}")
    print(f"  {'项目原价合计':<22}{result.price_cents / 100:>16,.2f}")
    print("-" * 62)
    print("【实收线】中心实收，对财务的主口径")
    for label, cents in result.charge_totals():
        print(f"  {label:<22}{cents / 100:>16,.2f}")
    print(f"  {'其中待查（已入账）':<20}{result.pending_cents / 100:>16,.2f}")
    print("-" * 62)

    if result.ok:
        print(f"结论：两条线都一致。{result.record_count} 笔记录、{result.item_count} 行明细；"
              f"折后五条汇总口径相同，实收四处（账面/查询页/统计页/按月）相同，"
              f"且没有待查记录。")
        if result.warn_count:
            print(f"另有 {result.warn_count} 条提示（不影响金额）：")
            for finding in result.findings[:20]:
                if finding.level == WARN:
                    print(f"  · {finding.message}")
        return 0

    if result.fail_count == 0 and result.pending_count:
        # 金额对得上，但有钱没人核过——不能算关账通过
        print(f"结论：金额口径一致，但还有 {result.pending_count} 笔待查（合计 "
              f"{result.pending_cents / 100:,.2f} 元）没核对。")
        print("  这些钱已经计入汇总，只是金额可疑（负数、返款大于收费等）。")
        print("  处理方式：在软件「统计 → 待查核对」逐笔确认，或用 "
              "tools/issues.py resolve 关掉问题。")
        for finding in result.findings:
            if finding.level == WARN:
                print(f"  [{finding.code}] {finding.message}")
        return 4

    print(f"结论：发现 {result.fail_count} 处不一致，{result.warn_count} 条提示。")
    for finding in result.findings:
        if finding.level == FAIL:
            print(f"  [{finding.code}] {finding.message}")
    for finding in result.findings:
        if finding.level == WARN:
            print(f"  [{finding.code}] {finding.message}")
    print("\n处理建议：不改计算规则。先按记录号定位原始凭证，"
          "确认是录入错误就改这一条，确认是口径问题就补规则并在文档里记明。")
    return 3


if __name__ == "__main__":
    sys.exit(main())
