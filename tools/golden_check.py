# -*- coding: utf-8 -*-
"""金标准指纹校验：真实账库只留在本机，仓库只存数字指纹。

用法：
    python tools/golden_check.py              # 用本机真实库副本跑指纹校验
    python tools/golden_check.py --db 路径    # 指定要校验的账库（内部会先复制）
    python tools/golden_check.py --json 路径  # 指定指纹文件

指纹文件只含数字与项目 code，不含姓名、单位、证件号、卡号。
校验会从各统计入口与导出各取一遍数，任何一处改坏都报“哪个入口、差多少分”。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ledger import exporter as exporter_mod  # noqa: E402
from ledger.database import Database  # noqa: E402

DEFAULT_JSON = ROOT / "tests" / "fixtures" / "golden_fingerprint.json"
MONEY_FIELDS = {"book_cents", "charge_cents", "price_cents", "refund_cents",
                "final_cents", "amount_sum_cents", "final_sum_cents"}


def default_real_db() -> Path:
    env = os.environ.get("LEDGER_GOLDEN_DB")
    if env:
        return Path(env)
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return root / "体检中心台账" / "ledger.db"


def load_expected(path=DEFAULT_JSON) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _lines_hash(records) -> str:
    """对「日期 + 金额(实收) + 折后(含明细)」序列做 SHA256，不含任何个人信息。"""
    seq = []
    for rec in records:
        lines = sorted(
            (int(it.get("final_amount_cents") or 0),
             int(it.get("quantity") or 0),
             int(it.get("unit_price_cents") or 0),
             str(it.get("item_code") or ""))
            for it in rec.get("items", [])
        )
        seq.append((str(rec.get("record_date") or ""),
                    int(rec.get("real_cents") or 0),
                    int(rec.get("total_cents") or 0),
                    tuple(lines)))
    seq.sort()
    payload = json.dumps(seq, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def collect_actual(db):
    """从各入口取数，返回 (指纹字典, overview 原始结构)。"""
    totals = db.stats_totals()
    months = db.stats_by_month()
    items = db.stats_by_item()
    overview = db.stats_charge_overview()
    records = db.get_records_with_items()

    overview_months = {m.get("month"): m for m in overview.get("months", [])}
    by_month = {}
    for row in months:
        month = row.get("month")
        om = overview_months.get(month, {})
        by_month[month] = {
            "record_count": int(row.get("record_count") or 0),
            "quantity": int(row.get("total_quantity") or 0),
            "price_cents": int(row.get("total_price_cents") or 0),
            "refund_cents": int(row.get("total_refund_cents") or 0),
            "charge_cents": int(om.get("charge_cents") or 0),
        }

    by_item = {}
    for row in items:
        code = str(row.get("item_code") or "")
        by_item[code] = {
            "record_count": int(row.get("record_count") or 0),
            "quantity": int(row.get("total_quantity") or 0),
            "price_cents": int(row.get("total_price_cents") or 0),
            "refund_cents": int(row.get("total_refund_cents") or 0),
        }

    actual = {
        "record_count": int(totals.get("record_count") or 0),
        "book_cents": int(totals.get("total_refund_cents") or 0),
        "charge_cents": int(overview.get("totals", {}).get("charge_cents") or 0),
        "item_count": sum(len(r.get("items", [])) for r in records),
        "by_month": by_month,
        "by_item": by_item,
        "lines_hash": _lines_hash(records),
    }
    return actual, overview


def _fmt(label, expected, actual, money=True):
    if isinstance(expected, int) and isinstance(actual, int):
        unit = " 分" if money else ""
        return (f"{label}: 期望 {expected}{unit}，实际 {actual}{unit}，"
                f"差 {actual - expected:+d}{unit}")
    return f"{label}: 期望 {expected!r}，实际 {actual!r}"


def _cmp_scalar(issues, label, expected, actual, money=True):
    if expected != actual:
        issues.append(_fmt(label, expected, actual, money))


def compare_expected(expected, actual):
    """逐项比对指纹；每条差异都带入口名与差额。"""
    issues = []
    _cmp_scalar(issues, "stats_totals.record_count",
                expected.get("record_count"), actual.get("record_count"), money=False)
    _cmp_scalar(issues, "stats_totals.book_cents",
                expected.get("book_cents"), actual.get("book_cents"))
    _cmp_scalar(issues, "stats_charge_overview.totals.charge_cents",
                expected.get("charge_cents"), actual.get("charge_cents"))
    _cmp_scalar(issues, "get_records_with_items.item_count",
                expected.get("item_count"), actual.get("item_count"), money=False)
    _cmp_scalar(issues, "get_records_with_items.lines_hash",
                expected.get("lines_hash"), actual.get("lines_hash"), money=False)

    exp_months = expected.get("by_month", {})
    act_months = actual.get("by_month", {})
    for month in sorted(set(exp_months) | set(act_months)):
        exp = exp_months.get(month)
        act = act_months.get(month)
        if exp is None:
            issues.append(f"stats_by_month[{month}]: 出现指纹之外的月份 {act!r}")
            continue
        if act is None:
            issues.append(f"stats_by_month[{month}]: 缺少该月份")
            continue
        for field, money in (("record_count", False), ("quantity", False),
                             ("price_cents", True), ("refund_cents", True)):
            _cmp_scalar(issues, f"stats_by_month[{month}].{field}",
                        exp.get(field), act.get(field), money)
        _cmp_scalar(issues, f"stats_charge_overview.months[{month}].charge_cents",
                    exp.get("charge_cents"), act.get("charge_cents"))

    exp_items = expected.get("by_item", {})
    act_items = actual.get("by_item", {})
    for code in sorted(set(exp_items) | set(act_items)):
        exp = exp_items.get(code)
        act = act_items.get(code)
        if exp is None:
            issues.append(f"stats_by_item[{code}]: 出现指纹之外的项目")
            continue
        if act is None:
            issues.append(f"stats_by_item[{code}]: 缺少该项目")
            continue
        for field, money in (("record_count", False), ("quantity", False),
                             ("price_cents", True), ("refund_cents", True)):
            _cmp_scalar(issues, f"stats_by_item[{code}].{field}",
                        exp.get(field), act.get(field), money)
    return issues


def check_overview(overview, expected):
    """核对 stats_charge_overview 的合计/按月/按项目三块输出。"""
    issues = []
    totals = overview.get("totals", {})
    _cmp_scalar(issues, "stats_charge_overview.totals.record_count",
                expected.get("record_count"), int(totals.get("record_count") or 0),
                money=False)
    _cmp_scalar(issues, "stats_charge_overview.totals.final_cents",
                expected.get("book_cents"), int(totals.get("final_cents") or 0))
    _cmp_scalar(issues, "stats_charge_overview.totals.charge_cents",
                expected.get("charge_cents"), int(totals.get("charge_cents") or 0))

    exp_months = expected.get("by_month", {})
    act_months = {m.get("month"): m for m in overview.get("months", [])}
    for month in sorted(set(exp_months) | set(act_months)):
        exp = exp_months.get(month)
        act = act_months.get(month)
        if exp is None:
            issues.append(f"stats_charge_overview.months[{month}]: 出现指纹之外的月份")
            continue
        if act is None:
            issues.append(f"stats_charge_overview.months[{month}]: 缺少该月份")
            continue
        _cmp_scalar(issues, f"stats_charge_overview.months[{month}].record_count",
                    exp.get("record_count"), int(act.get("record_count") or 0), money=False)
        _cmp_scalar(issues, f"stats_charge_overview.months[{month}].quantity",
                    exp.get("quantity"), int(act.get("total_quantity") or 0), money=False)
        _cmp_scalar(issues, f"stats_charge_overview.months[{month}].final_cents",
                    exp.get("refund_cents"), int(act.get("final_cents") or 0))
        _cmp_scalar(issues, f"stats_charge_overview.months[{month}].charge_cents",
                    exp.get("charge_cents"), int(act.get("charge_cents") or 0))

    exp_items = expected.get("by_item", {})
    act_items = {i.get("item_code"): i for i in overview.get("items", [])}
    for code in sorted(set(exp_items) | set(act_items)):
        exp = exp_items.get(code)
        act = act_items.get(code)
        if exp is None:
            issues.append(f"stats_charge_overview.items[{code}]: 出现指纹之外的项目")
            continue
        if act is None:
            issues.append(f"stats_charge_overview.items[{code}]: 缺少该项目")
            continue
        _cmp_scalar(issues, f"stats_charge_overview.items[{code}].record_count",
                    exp.get("record_count"), int(act.get("record_count") or 0), money=False)
        _cmp_scalar(issues, f"stats_charge_overview.items[{code}].quantity",
                    exp.get("quantity"), int(act.get("total_quantity") or 0), money=False)
        _cmp_scalar(issues, f"stats_charge_overview.items[{code}].final_cents",
                    exp.get("refund_cents"), int(act.get("final_cents") or 0))
    return issues


def check_export(db, expected):
    """调用 export_excel 出临时文件，核对行数、金额列合计、折后列合计。"""
    import openpyxl  # noqa: PLC0415 - 只有校验导出时才需要

    issues = []
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "golden_export.xlsx"
        try:
            exporter_mod.export_excel(db, out)
        except Exception as exc:  # noqa: BLE001
            return [f"export_excel: 导出异常 {type(exc).__name__}: {exc}"]
        try:
            wb = openpyxl.load_workbook(out, data_only=True)
            rows = amount_cents = final_cents = 0
            for ws in wb.worksheets:
                headers = [c.value for c in ws[1]]
                if "姓名" not in headers or "金额" not in headers:
                    continue
                name_col = headers.index("姓名") + 1
                amount_col = headers.index("金额") + 1
                final_cols = [i + 1 for i, h in enumerate(headers) if h == "折后"]
                for r in range(2, ws.max_row + 1):
                    if ws.cell(r, name_col).value in (None, ""):
                        continue
                    rows += 1
                    amount_cents += int(round((ws.cell(r, amount_col).value or 0) * 100))
                    for col in final_cols:
                        final_cents += int(round((ws.cell(r, col).value or 0) * 100))
            wb.close()
        except Exception as exc:  # noqa: BLE001
            return [f"export_excel: 读取导出文件失败 {type(exc).__name__}: {exc}"]

    _cmp_scalar(issues, "export_excel.record_count",
                expected.get("record_count"), rows, money=False)
    _cmp_scalar(issues, "export_excel.amount_sum_cents",
                expected.get("charge_cents"), amount_cents)
    _cmp_scalar(issues, "export_excel.final_sum_cents",
                expected.get("book_cents"), final_cents)
    return issues


def check_database(db, expected):
    actual, overview = collect_actual(db)
    issues = compare_expected(expected, actual)
    issues.extend(check_overview(overview, expected))
    issues.extend(check_export(db, expected))
    return issues


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="金标准指纹校验（只读真实账库副本）")
    parser.add_argument("--db", default=str(default_real_db()), help="真实账库路径")
    parser.add_argument("--json", default=str(DEFAULT_JSON), help="指纹 JSON 路径")
    args = parser.parse_args(argv)
    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"未找到本机真实账库：{db_path}")
        return 2
    expected = load_expected(args.json)
    with tempfile.TemporaryDirectory() as tmp:
        copy_path = Path(tmp) / "golden_copy.db"
        shutil.copy2(db_path, copy_path)
        db = Database(copy_path)
        issues = check_database(db, expected)
    if issues:
        print(f"金标准校验失败：{len(issues)} 项不一致")
        for line in issues:
            print(" -", line)
        return 1
    print(f"金标准校验通过：record_count={expected['record_count']} "
          f"book_cents={expected['book_cents']} charge_cents={expected['charge_cents']} "
          f"item_count={expected['item_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
