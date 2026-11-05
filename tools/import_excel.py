# -*- coding: utf-8 -*-
"""Excel 台账导入命令行入口（金额闭环版）。

用法：
    python tools/import_excel.py <xlsx路径> [数据库路径] [--year 2026]
                                 [--control 钱条=214727.43] [--issues-csv 输出.csv]

金额处理规则：
  * 金额类行一律入账，解析不出金额的标记为"待查"后仍然入账，不丢弃；
  * 合计行、完全重复行、无日期行拒绝入库，但金额逐笔记账，参与恒等式核对；
  * 每行原始值与行号写入 import_issues，可按行号回源表定位、修复、重导。

退出码：0 全部通过；2 有待查项需人工确认；3 差额超出容差或恒等式不闭合。
"""
import argparse
import csv
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger import money_guard as mg
from ledger.database import Database
from ledger.importer import import_workbook


def parse_controls(items):
    """--control 钱条=214727.43 -> {'钱条': 21472743}"""
    result = {}
    for raw in items or []:
        if "=" not in raw:
            continue
        name, value = raw.split("=", 1)
        try:
            result[name.strip()] = int(round(float(value) * 100))
        except ValueError:
            continue
    return result


def write_issues_csv(path, reports):
    rows = []
    for rep in reports:
        for it in rep.issues:
            rows.append({
                "渠道": it["sheet"], "Excel行号": it["row_no"], "级别": it["severity"],
                "问题代码": it["code"], "问题": it["title"], "说明": it["message"],
                "涉及金额": f"{it['amount_cents'] / 100:.2f}",
            })
    if not path:
        return 0
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else
                                ["渠道", "Excel行号", "级别", "问题代码", "问题", "说明", "涉及金额"])
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def main():
    parser = argparse.ArgumentParser(description="把 Excel 台账导入数据库（金额闭环）")
    parser.add_argument("xlsx", help="Excel 台账文件路径")
    parser.add_argument("db", nargs="?", default="artifacts/import-test.db", help="目标数据库路径")
    parser.add_argument("--year", type=int, default=2026, help="日期列缺省年份（默认 2026）")
    parser.add_argument("--operator", default="Excel导入", help="记账人标记")
    parser.add_argument("--control", action="append", default=[],
                        help="外部控制总额，格式 渠道=金额（可重复）。不传则用源表合计行作参照")
    parser.add_argument("--issues-csv", default="", help="把逐行问题清单写成 CSV")
    args = parser.parse_args()

    xlsx = Path(args.xlsx)
    if not xlsx.exists():
        print(f"文件不存在：{xlsx}")
        return 2

    controls = parse_controls(args.control)
    db_path = Path(args.db)
    fresh = not db_path.exists()

    db = Database(db_path)
    t0 = time.perf_counter()
    reports, skipped_sheets = import_workbook(
        db, xlsx, year=args.year, operator=args.operator, dedupe=True)
    elapsed = time.perf_counter() - t0

    print(f"{'新建' if fresh else '追加'}数据库：{db_path}（记账人：{args.operator}）")
    if skipped_sheets:
        print("跳过的工作表（名称不在台账类型中）：", skipped_sheets)

    worst = 0
    grand = {"accepted": 0, "pending": 0, "rejected": 0, "issues": 0}
    for rep in reports:
        print(f"\n=== [{rep.sheet}] 批次 #{rep.batch_id} ===")
        print(f"  行：总 {rep.rows_total} → 采纳 {rep.rows_accepted} / 待查 {rep.rows_pending}"
              f" / 剔除 {rep.rows_rejected}（合计行 {rep.rows_total_line}、重复行 {rep.rows_duplicate}）")
        print(f"  金额：采纳 {rep.accepted_cents / 100:,.2f} | 待查 {rep.pending_cents / 100:,.2f}"
              f" | 剔除 {rep.rejected_cents / 100:,.2f} | 入账合计 {rep.excel_final_sum_cents / 100:,.2f}")

        closure_ok = rep.closure_diff_cents == 0
        print(f"  恒等式：源表明细 {rep.source_detail_cents / 100:,.2f} = 采纳 + 待查 + 剔除 →"
              f" {'闭合' if closure_ok else f'不闭合，残差 {rep.closure_diff_cents / 100:+.2f}'}")
        if not closure_ok:
            worst = max(worst, 3)

        if rep.rows_skipped_duplicate:
            print(f"  判重：{rep.date_min}~{rep.date_max} 有 {rep.rows_skipped_duplicate} 行"
                  f"库内已存在同日期同姓名同金额，已跳过（未重复入账）")

        control = controls.get(rep.sheet)
        if control is None:
            # 没有明细之外的独立总额时不假装对平：只报内部恒等式，
            # 源表合计行仅作参考（它由明细加出来，不能验证明细本身）
            print(f"  核对：未提供外部控制总额，只做内部恒等式校验（{rep.status}）")
            if rep.total_line_cents:
                print(f"        参考：源表合计行 {rep.total_line_cents / 100:,.2f}，"
                      f"与入账差 {(rep.total_line_cents - rep.excel_final_sum_cents) / 100:+,.2f}"
                      f"（内部来源，仅供比对）")
        else:
            rec = mg.reconcile(control, rep.excel_final_sum_cents)
            print(f"  核对：控制总额 {control / 100:,.2f}（外部来源）vs 入账 "
                  f"{rep.excel_final_sum_cents / 100:,.2f} → {rec.status}")
            print(f"        {rec.reason}")
            if rec.status == mg.FAIL:
                worst = max(worst, 3)

        by_code = {}
        for it in rep.issues:
            by_code.setdefault(it["code"], 0)
            by_code[it["code"]] += 1
        if by_code:
            print("  问题：" + "，".join(
                f"{mg.RULES[code].title}×{n}" for code, n in
                sorted(by_code.items(), key=lambda kv: -kv[1])))
            worst = max(worst, 2)
        grand["accepted"] += rep.rows_accepted
        grand["pending"] += rep.rows_pending
        grand["rejected"] += rep.rows_rejected
        grand["issues"] += len(rep.issues)

    print(f"\n合计：采纳 {grand['accepted']} 行 / 待查 {grand['pending']} 行"
          f" / 剔除 {grand['rejected']} 行，问题 {grand['issues']} 条，耗时 {elapsed:.2f}s")

    if args.issues_csv:
        n = write_issues_csv(args.issues_csv, reports)
        print(f"问题清单已写出：{args.issues_csv}（{n} 条）")

    if grand["pending"]:
        print("\n待查行已入账（check_status='pending'），需人工确认后才能视为对平。")
        print("查看：python tools/issues.py list   处理：python tools/issues.py resolve <id> --note '原因'")
    return worst


if __name__ == "__main__":
    raise SystemExit(main())
