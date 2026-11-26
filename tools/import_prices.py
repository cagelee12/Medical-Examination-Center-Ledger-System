# -*- coding: utf-8 -*-
"""从真实台账统计「体检项目默认单价 / 每份返款」并写入价格表。

用法：
    python tools/import_prices.py <台账xlsx> [数据库路径] [选项]

选项：
    --apply              真正写库（默认只预览，不改任何数据）
    --min-samples N      样本数低于 N 的项目标记"样本少"（默认 10，只影响提示）
    --csv 路径           把对照表导出成 CSV
    --no-backup          --apply 时不做备份（不建议）

为什么不直接抄台账里最常见的数字：
  * 单价 0 / 空的单元格表示"这次没收钱"，不是行情，必须排除；
  * 单价和返款要成对取众数，分别取会拼出台账里不存在的组合；
  * 「普检」列填的是人数不是金额，一律不设默认单价。

退出码：0 正常（含预览）；2 有项目因缺少有效样本被保留原值；3 数据库无法写入。
"""
import argparse
import csv
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger.pricing import DEFAULT_MIN_SAMPLES, scan_workbook, suggest_all


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="从台账统计并导入项目默认价格")
    parser.add_argument("xlsx", help="台账工作簿路径（.xlsx）")
    parser.add_argument("db", nargs="?", default=None, help="目标数据库路径")
    parser.add_argument("--apply", action="store_true", help="写入数据库（默认只预览）")
    parser.add_argument("--min-samples", type=int, default=DEFAULT_MIN_SAMPLES,
                        help=f"样本少阈值，默认 {DEFAULT_MIN_SAMPLES}")
    parser.add_argument("--csv", default=None, help="对照表导出路径")
    parser.add_argument("--no-backup", action="store_true", help="写库前不做备份")
    return parser.parse_args(argv)


def default_db_path():
    import os
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "体检中心台账" / "ledger.db"


def load_items(db_path):
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT code, name, price_cents, refund_cents, default_quantity, enabled "
            "FROM items ORDER BY sort_order, code").fetchall()
    finally:
        con.close()
    return {row["code"]: dict(row) for row in rows}


def backup_db(db_path):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = db_path.with_name(f"{db_path.stem}.bak-prices-{stamp}{db_path.suffix}")
    shutil.copy2(db_path, target)
    return target


def apply_prices(db_path, changes):
    """单事务写入，任何一项失败整体回滚。"""
    con = sqlite3.connect(str(db_path))
    try:
        with con:
            for code, price_cents, refund_cents in changes:
                con.execute(
                    "UPDATE items SET price_cents=?, refund_cents=? WHERE code=?",
                    (price_cents, refund_cents, code),
                )
    finally:
        con.close()


def yuan(cents):
    return f"{cents / 100:,.2f}"


def main(argv=None):
    args = parse_args(argv)
    xlsx = Path(args.xlsx)
    if not xlsx.exists():
        print(f"找不到台账文件：{xlsx}")
        return 3
    db_path = Path(args.db) if args.db else default_db_path()
    if not db_path.exists():
        print(f"找不到数据库：{db_path}")
        return 3

    items = load_items(db_path)
    scan = scan_workbook(xlsx, known_names={item["name"]: code for code, item in items.items()})
    suggestions = suggest_all(scan.counters, min_samples=args.min_samples,
                              quantity_only=scan.quantity_only,
                              total_rows=scan.total_rows)

    print(f"台账：{xlsx}（工作表 {'、'.join(scan.sheets)}）")
    print(f"目标库：{db_path}")
    print()

    changes, kept, low = [], [], []
    head = (f"{'项目':<12}{'有效样本':>8}{'主流占比':>8}  "
            f"{'现单价':>9}{'现返款':>9}  {'新单价':>9}{'新返款':>9}{'折后价':>9}  说明")
    print(head)
    print("-" * 96)

    for code, item in items.items():
        sug = suggestions.get(code)
        if sug is None:
            kept.append((item, "台账本月没有有效价格"))
            print(f"{item['name']:<12}{'—':>8}{'—':>8}  "
                  f"{yuan(item['price_cents']):>9}{yuan(item['refund_cents']):>9}  "
                  f"{'保留':>9}{'保留':>9}{'':>9}  台账本月没有有效价格，保留原值")
            continue
        if sug.quantity_only:
            note = "台账这一列是份数/人数，不设单价"
            if item["price_cents"] or item["refund_cents"]:
                changes.append((code, 0, 0))
                print(f"{item['name']:<12}{sug.total_rows:>8}{'—':>8}  "
                      f"{yuan(item['price_cents']):>9}{yuan(item['refund_cents']):>9}  "
                      f"{yuan(0):>9}{yuan(0):>9}{yuan(0):>9}  {note}（原值已清零）")
            else:
                print(f"{item['name']:<12}{sug.total_rows:>8}{'—':>8}  "
                      f"{yuan(item['price_cents']):>9}{yuan(item['refund_cents']):>9}  "
                      f"{'不变':>9}{'不变':>9}{'':>9}  {note}")
            continue

        same = (sug.price_cents == item["price_cents"]
                and sug.refund_cents == item["refund_cents"])
        final_cents = sug.refund_cents * item["default_quantity"]
        marks = []
        if sug.low_samples:
            marks.append(f"样本少（{sug.samples} 条）请人工复核")
            low.append((item, sug))
        flag = "；".join(marks)
        if same:
            print(f"{item['name']:<12}{sug.samples:>8}{sug.share:>7.1f}%  "
                  f"{yuan(item['price_cents']):>9}{yuan(item['refund_cents']):>9}  "
                  f"{'不变':>9}{'不变':>9}{'':>9}  {flag}")
            continue
        changes.append((code, sug.price_cents, sug.refund_cents))
        print(f"{item['name']:<12}{sug.samples:>8}{sug.share:>7.1f}%  "
              f"{yuan(item['price_cents']):>9}{yuan(item['refund_cents']):>9}  "
              f"{yuan(sug.price_cents):>9}{yuan(sug.refund_cents):>9}{yuan(final_cents):>9}  {flag}")

    unknown = {code: counter for code, counter in scan.counters.items()
               if code.startswith("label:") and counter}
    if unknown:
        print("\n台账里有、价格表里没有的项目（不会自动新建，需要时请在软件里手动添加）：")
        for code, counter in sorted(unknown.items(), key=lambda kv: -sum(kv[1].values())):
            name = code.split(":", 1)[1]
            valid = [(p, r or 0, n) for (p, r), n in counter.items() if p and p > 0]
            valid.sort(key=lambda x: -x[2])
            top = "  ".join(f"{yuan(p)}→{yuan(r)}×{n}" for p, r, n in valid[:3]) or "无有效价格"
            print(f"  {name:<14} 样本 {sum(counter.values()):>4}   {top}")

    if args.csv:
        export_csv(args.csv, items, suggestions, changes)

    print()
    if not changes:
        print("没有需要改动的项目，价格表已是最新。")
    elif args.apply:
        if not args.no_backup:
            target = backup_db(db_path)
            print(f"已备份数据库：{target}")
        try:
            apply_prices(db_path, changes)
        except sqlite3.OperationalError as exc:
            print(f"写入失败（数据库可能正被软件占用，请先关闭软件）：{exc}")
            return 3
        print(f"已写入 {len(changes)} 个项目的默认单价与每份返款。")
    else:
        print(f"预览模式：共 {len(changes)} 个项目待更新，加 --apply 才会真正写库。")

    if low:
        print("\n以下项目样本偏少，建议按实际收费复核：")
        for item, sug in low:
            print(f"  {item['name']}：样本 {sug.samples} 条，建议 {yuan(sug.price_cents)} / "
                  f"{yuan(sug.refund_cents)}")
    if kept:
        print(f"\n{len(kept)} 个项目本月没有有效价格，保留原值：" +
              "、".join(item["name"] for item, _ in kept))
    return 2 if kept else 0


def export_csv(path, items, suggestions, changes):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    changed = {code for code, _p, _r in changes}
    rows = []
    for code, item in items.items():
        sug = suggestions.get(code)
        rows.append({
            "项目": item["name"],
            "代码": code,
            "有效样本": sug.samples if sug else 0,
            "主流占比%": round(sug.share, 1) if sug else "",
            "现单价": yuan(item["price_cents"]),
            "现返款": yuan(item["refund_cents"]),
            "建议单价": yuan(sug.price_cents) if sug else "保留",
            "建议返款": yuan(sug.refund_cents) if sug else "保留",
            "建议折后价": yuan(sug.refund_cents * item["default_quantity"]) if sug else "",
            "是否改动": "是" if code in changed else "否",
            "样本少": "是" if (sug and sug.low_samples) else "",
        })
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"\n对照表已导出：{path}")


if __name__ == "__main__":
    sys.exit(main())
