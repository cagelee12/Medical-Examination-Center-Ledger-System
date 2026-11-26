"""核对手工台账 .xls：结构、日期、金额、明细自洽、重复、格式问题。

只读脚本，不修改原文件。用法：
    python tools/audit_ledger_xls.py <文件> --month 9 [--max-day 30] [--out 报告.md]

检查口径与 ledger/importer.py 保持一致（别名表、日期解析、折后列配对）。
"""
import argparse
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import xlrd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ledger.importer import DATE_PREFIX, LABEL_ALIAS, MONTH_DAY  # noqa: E402

CHANNELS = ["单位刷卡", "钱条", "禾连", "采越健康", "下午前台"]
FOLDERS = ("折后", "折扣")
SEV_ERROR, SEV_CHECK, SEV_INFO = "错误", "待确认", "提示"


def to_dec(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    text = str(value).strip().replace("，", "").replace("￥", "").replace("¥", "").replace("元", "")
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def raw_value(sh, r, c):
    """单元格原值；日期单元格转成 date，文本去首尾空白。"""
    if r >= sh.nrows or c >= sh.ncols:
        return None
    cell = sh.cell(r, c)
    if cell.ctype == xlrd.XL_CELL_DATE:
        try:
            return xlrd.xldate_as_datetime(cell.value, sh.book.datemode).date()
        except Exception:
            return cell.value
    if cell.ctype == xlrd.XL_CELL_EMPTY or cell.ctype == xlrd.XL_CELL_BLANK:
        return None
    if cell.ctype == xlrd.XL_CELL_NUMBER:
        return cell.value
    text = str(cell.value).strip()
    return text or None


def layout(headers):
    if len(headers) >= 3 and (headers[1] or "") == "单位":
        return 2, 3, 4, True
    return 1, 2, 3, False


def column_items(headers, first_item):
    """[(数量列, 折后列或None, 标签, 折后标签)]，0 基列号。"""
    items, c = [], first_item
    while c < len(headers):
        label = (headers[c] or "").strip()
        if not label:
            c += 1
            continue
        if label in FOLDERS:
            c += 1
            continue
        nxt = (headers[c + 1] or "").strip() if c + 1 < len(headers) else None
        if nxt in FOLDERS:
            items.append((c, c + 1, label, nxt))
            c += 2
            continue
        items.append((c, None, label, None))
        c += 1
    return items


def parse_date(value, year):
    """与 importer.parse_date_cell 同口径，额外返回"是否原始日期单元格"。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        text = format(Decimal(str(value)), "f")
        m = MONTH_DAY.match(text)
        if m and 1 <= int(m.group(1)) <= 12 and 1 <= int(m.group(2)) <= 31:
            return date(year, int(m.group(1)), int(m.group(2)))
        return None
    m = DATE_PREFIX.match(str(value))
    if m and 1 <= int(m.group(1)) <= 12 and 1 <= int(m.group(2)) <= 31:
        return date(year, int(m.group(1)), int(m.group(2)))
    return None


def audit_sheet(sh, month, year, max_day):
    headers = [(str(raw_value(sh, 0, c) or "")).strip() for c in range(sh.ncols)]
    name_col, amount_col, first_item, has_unit = layout(headers)
    items = column_items(headers, first_item)
    issues = []
    stats = Counter()
    dates = Counter()
    amounts = []
    dup_counter = Counter()
    person_counter = Counter()
    unknown_labels = set()

    def add(row_no, kind, sev, detail):
        issues.append({"row": row_no, "kind": kind, "sev": sev, "detail": detail})

    # 空表头但有数据的列
    for c in range(sh.ncols):
        if c < first_item or headers[c]:
            continue
        if any(raw_value(sh, r, c) is not None for r in range(1, sh.nrows)):
            add(0, "空表头有数据", SEV_ERROR, f"第 {c + 1} 列没有表头但有数据，导入时会被忽略")

    prev_date = None
    prev_name = None
    for r in range(1, sh.nrows):
        row_no = r + 1
        values = [raw_value(sh, r, c) for c in range(sh.ncols)]
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in values):
            continue
        stats["rows_total"] += 1

        # ---- 日期 ----
        raw_date = values[0]
        parsed = parse_date(raw_date, year)
        if parsed is None:
            if prev_date is None:
                stats["no_date_skipped"] += 1
                add(row_no, "日期缺失", SEV_ERROR, f"首行日期为空/无法识别（{raw_date!r}），该行会被跳过")
                record_date = None
            else:
                stats["date_filled"] += 1
                record_date = prev_date
        else:
            record_date = parsed
            if record_date.month != month:
                stats["cross_month"] += 1
                add(row_no, "跨月日期", SEV_ERROR,
                    f"日期 {raw_date!r} → {record_date.isoformat()}，不属于本月（疑似上月残留或录错）")
            elif record_date.day > max_day:
                add(row_no, "日期超范围", SEV_CHECK,
                    f"日期 {raw_date!r} → {record_date.isoformat()}，超出本月天数/本文件范围")
            if prev_date and record_date < prev_date and record_date.month == prev_date.month:
                stats["backjump"] += 1
                add(row_no, "日期回跳", SEV_CHECK,
                    f"{prev_date.month}.{prev_date.day} 之后出现 {raw_date!r}，日期回跳，"
                    f"可能是 {record_date.month}.{record_date.day}0 被 Excel 存成 "
                    f"{record_date.month}.{record_date.day}")
            if isinstance(raw_date, (int, float)) and record_date.day <= 3:
                add(row_no, "日期歧义", SEV_CHECK,
                    f"{raw_date!r} 既可能是 {record_date.day} 日也可能是 {record_date.day}0 日")
        if record_date:
            dates[record_date.isoformat()] += 1
        prev_date = record_date or prev_date

        # ---- 姓名 / 单位 ----
        name_raw = values[name_col] if name_col < len(values) else None
        if name_raw is None or not str(name_raw).strip():
            stats["name_filled"] += 1
            person = prev_name
            if person is None:
                add(row_no, "姓名缺失", SEV_ERROR, "姓名为空且上方无可沿用，该行会被跳过")
            else:
                add(row_no, "姓名合并沿用", SEV_INFO, f"姓名为空，导入时沿用上一行「{person}」")
        else:
            person = str(name_raw).strip()
            if isinstance(name_raw, str) and name_raw != person:
                add(row_no, "姓名带空格", SEV_INFO, f"姓名「{name_raw}」首尾有空白")
            if re.search(r"\d", person):
                add(row_no, "姓名含数字", SEV_CHECK, f"姓名「{person}」含数字，疑似串行")
        prev_name = person

        unit = ""
        if has_unit:
            unit_raw = values[1]
            unit = str(unit_raw).strip() if unit_raw is not None else ""
            if isinstance(unit_raw, str) and unit_raw != unit:
                add(row_no, "单位带空格", SEV_INFO, f"单位「{unit_raw}」首尾有空白")
            if not unit:
                add(row_no, "单位缺失", SEV_CHECK, "单位为空（同客户查重依赖单位+姓名）")

        # ---- 金额 ----
        amount_raw = values[amount_col] if amount_col < len(values) else None
        amount = to_dec(amount_raw)
        if amount_raw is None:
            add(row_no, "金额为空", SEV_CHECK, "金额列为空")
        elif amount is None:
            add(row_no, "金额非数值", SEV_ERROR, f"金额「{amount_raw}」不是数字")
        else:
            amounts.append((row_no, amount))
            if amount < 0:
                add(row_no, "金额为负", SEV_ERROR, f"金额 {amount}")
            elif amount == 0:
                stats["amount_zero"] += 1
                add(row_no, "金额为 0", SEV_INFO, "金额 0（体检卡/免费项目可能正常，需核对）")
            elif amount > 5000:
                add(row_no, "金额偏大", SEV_CHECK, f"金额 {amount}，请确认是否为单人")

        # ---- 项目明细 ----
        price_sum = Decimal(0)
        final_sum = Decimal(0)
        detail_count = 0
        for col, final_col, label, folder in items:
            value = values[col] if col < len(values) else None
            final_value = values[final_col] if final_col is not None and final_col < len(values) else None
            if value is None and final_value is None:
                continue
            if label not in LABEL_ALIAS and not label.endswith("原价"):
                unknown_labels.add(label)
            qty = to_dec(value)
            if final_col is None:
                if qty is None:
                    add(row_no, "数量非数值", SEV_CHECK, f"「{label}」值 {value!r} 不是数字")
                elif qty < 0:
                    add(row_no, "数量为负", SEV_ERROR, f"「{label}」数量 {qty}")
                elif qty != int(qty):
                    add(row_no, "数量为小数", SEV_CHECK, f"「{label}」数量 {qty}")
                elif qty > 20:
                    add(row_no, "数量偏大", SEV_CHECK, f"「{label}」数量 {qty}")
                detail_count += 1
                continue
            price = to_dec(value)
            final = to_dec(final_value)
            if value is not None and price is None:
                add(row_no, "原价非数值", SEV_CHECK, f"「{label}」原价 {value!r} 不是数字")
            if final_value is not None and final is None:
                add(row_no, "折后非数值", SEV_CHECK, f"「{label}」折后 {final_value!r} 不是数字")
            if price is not None and final is not None:
                if folder == "折扣" and 0 < final <= 1:
                    final = (price * final).quantize(Decimal("0.01"))
                price_sum += price
                final_sum += final
            elif price is not None:
                price_sum += price
            elif final is not None:
                final_sum += final
                add(row_no, "只有折后无原价", SEV_CHECK, f"「{label}」只填了折后 {final}")
            detail_count += 1

        if detail_count == 0 and amount and amount > 0:
            stats["amount_only"] += 1
            add(row_no, "纯金额行", SEV_INFO, f"金额 {amount} 但所有项目列都空（入库后无明细）")
        if detail_count > 0 and (amount_raw is None or amount == 0) and final_sum > 0:
            add(row_no, "项目有值金额空", SEV_CHECK, f"折后合计 {final_sum} 但金额列为空/0")
        if final_sum > price_sum > 0:
            add(row_no, "折后大于原价", SEV_ERROR, f"折后合计 {final_sum} > 原价合计 {price_sum}")
        if price_sum and amount and abs(final_sum - amount) > 0:
            stats["final_ne_amount"] += 1

        # ---- 重复 ----
        signature = tuple(str(v).strip() if isinstance(v, str) else v for v in values)
        dup_counter[signature] += 1
        if record_date and person:
            person_counter[(record_date, unit, person, str(amount), str(final_sum))] += 1

    # 汇总重复
    for signature, count in dup_counter.items():
        if count > 1:
            add(0, "完全重复行", SEV_CHECK, f"有 {count} 行内容完全相同：{signature[:5]}")
    for key, count in person_counter.items():
        if count > 1 and key[3] not in ("None", "0"):
            add(0, "同人同日同额重复", SEV_CHECK,
                f"{key[0]} {key[1]} {key[2]} 金额 {key[3]} 折后合计 {key[4]} 出现 {count} 次")

    return {
        "sheet": sh.name,
        "rows_total": stats["rows_total"],
        "cols": sh.ncols,
        "items": len(items),
        "amount_sum": sum(a for _, a in amounts),
        "amount_count": len(amounts),
        "amount_max": max((a for _, a in amounts), default=Decimal(0)),
        "dates": dates,
        "issues": issues,
        "unknown_labels": sorted(unknown_labels),
        "stats": stats,
        "headers": headers,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--month", type=int, required=True)
    ap.add_argument("--year", type=int, default=2026)
    ap.add_argument("--max-day", type=int, default=31)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    lines = [f"# 台账核对报告（{args.year} 年 {args.month} 月）", ""]
    for path in args.files:
        wb = xlrd.open_workbook(path)
        lines.append(f"## {Path(path).name}")
        lines.append("")
        lines.append(f"工作表：{', '.join(wb.sheet_names())}")
        lines.append("")
        unknown_sheets = [s for s in wb.sheet_names() if s not in CHANNELS]
        if unknown_sheets:
            lines.append(f"⚠️ 无法匹配台账类型的工作表（导入时会被跳过）：{unknown_sheets}")
            lines.append("")
        for name in wb.sheet_names():
            if name not in CHANNELS:
                continue
            result = audit_sheet(wb.sheet_by_name(name), args.month, args.year, args.max_day)
            print(f"[{Path(path).name} / {name}] 行 {result['rows_total']}，"
                  f"列 {result['cols']}，项目列 {result['items']}，"
                  f"金额合计 {result['amount_sum']}，问题 {len(result['issues'])}")
            lines.append(f"### {name}")
            lines.append("")
            d = result["dates"]
            span = f"{min(d)} ~ {max(d)}（{len(d)} 个日期）" if d else "（无有效日期）"
            lines.append(f"- 数据行 {result['rows_total']}，列数 {result['cols']}，项目列 {result['items']}")
            lines.append(f"- 金额列合计 {result['amount_sum']}（{result['amount_count']} 行有金额，"
                         f"最大 {result['amount_max']}）")
            lines.append(f"- 日期范围 {span}")
            if result["unknown_labels"]:
                lines.append(f"- 未收录的项目名（导入时自动新建）：{result['unknown_labels']}")
            lines.append("")
            for sev in (SEV_ERROR, SEV_CHECK, SEV_INFO):
                grouped = [i for i in result["issues"] if i["sev"] == sev]
                if not grouped:
                    continue
                lines.append(f"**{sev}（{len(grouped)}）**")
                lines.append("")
                for item in grouped:
                    where = f"第 {item['row']} 行" if item["row"] else "整表"
                    lines.append(f"- {where} · {item['kind']}：{item['detail']}")
                lines.append("")
        lines.append("")
    text = "\n".join(lines)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"\n报告已写入 {args.out}")


if __name__ == "__main__":
    main()
