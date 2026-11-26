# -*- coding: utf-8 -*-
"""待查问题台账的查看与关闭。

用法：
    python tools/issues.py list [--db 路径] [--batch 12] [--all]
    python tools/issues.py resolve <问题id> --note "已核收银日结，确为冲销" [--db 路径]
    python tools/issues.py export 输出.csv [--db 路径]

关闭一条问题 = 声明"这一行的金额已人工确认"。只有全部 open 关闭后，
该批次才能从"待查"转为"已对平"。
"""
import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger.database import Database


def main():
    parser = argparse.ArgumentParser(description="导入问题台账")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="列出未关闭的问题")
    p_list.add_argument("--db", default=str(Path("artifacts/ledger-2026.db")))
    p_list.add_argument("--batch", type=int, default=None)
    p_list.add_argument("--all", action="store_true", help="包含已关闭的")
    p_list.add_argument("--limit", type=int, default=200)

    p_res = sub.add_parser("resolve", help="关闭一条问题")
    p_res.add_argument("issue_id", type=int)
    p_res.add_argument("--note", required=True, help="处理依据，必须写清怎么确认的")
    p_res.add_argument("--by", default="管理员")
    p_res.add_argument("--db", default=str(Path("artifacts/ledger-2026.db")))

    p_exp = sub.add_parser("export", help="导出问题清单 CSV")
    p_exp.add_argument("out")
    p_exp.add_argument("--db", default=str(Path("artifacts/ledger-2026.db")))

    args = parser.parse_args()
    db = Database(args.db)

    if args.cmd == "list":
        rows = db.get_import_issues(batch_id=args.batch, status=None if args.all else "open")
        if not rows:
            print("没有未关闭的问题。")
            return 0
        print(f"{'ID':>5} {'渠道':<10} {'行号':>5} {'级别':<7} {'问题':<12} 说明")
        for row in rows[:args.limit]:
            print(f"{row['id']:>5} {row['sheet']:<10} {row['row_no']:>5} "
                  f"{row['severity']:<7} {row['title']:<12} {row['message'][:60]}")
        if len(rows) > args.limit:
            print(f"…另有 {len(rows) - args.limit} 条，用 --limit 调整或导出 CSV")
        return 0

    if args.cmd == "resolve":
        db.resolve_import_issue(args.issue_id, args.note, operator=args.by)
        print(f"问题 #{args.issue_id} 已关闭：{args.note}")
        return 0

    rows = db.get_import_issues(status=None)
    with open(args.out, "w", newline="", encoding="utf-8-sig") as fh:
        fields = ["id", "batch_id", "sheet", "row_no", "severity", "code", "title",
                  "message", "amount_cents", "status", "resolution"]
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            row = dict(row)
            row["amount_cents"] = f"{row['amount_cents'] / 100:.2f}"
            writer.writerow(row)
    print(f"已导出 {len(rows)} 条到 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
