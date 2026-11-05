# -*- coding: utf-8 -*-
"""真实台账数据体检脚本（只读分析，不修改源文件）。"""
import openpyxl
from decimal import Decimal

P = r"C:\Users\admin\Desktop\2026.8.1-8.31.xlsx111.xlsx"
wb = openpyxl.load_workbook(P, data_only=True)


def to_decimal(v):
    try:
        if isinstance(v, str):
            return Decimal(v.strip())
        if isinstance(v, (int, float)):
            return Decimal(str(v))
    except Exception:
        return None
    return None


for ws in wb.worksheets:
    hdr = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    if ws.title == "单位刷卡":
        name_c, amt_c, item_start = 3, 4, 5
    else:
        name_c, amt_c, item_start = 2, 3, 4

    no_items = []
    name_none = []
    amt_none = []
    final_only = []
    price_only = 0
    subcent = []
    strnum = 0
    total_final_sum = Decimal(0)
    total_price_sum = Decimal(0)

    max_col = ws.max_column
    max_row = ws.max_row
    for r in range(2, max_row + 1):
        itemvals = [ws.cell(r, c).value for c in range(item_start, max_col + 1)]
        has_item = any(v is not None and str(v).strip() != "" for v in itemvals)
        nm = ws.cell(r, name_c).value
        am = ws.cell(r, amt_c).value
        if not has_item:
            no_items.append((r, nm, am))
        if nm is None or str(nm).strip() == "":
            name_none.append(r)
        if am is None:
            amt_none.append(r)

        c = item_start
        while c <= max_col:
            lab = hdr[c - 1]
            if lab is None:
                c += 1
                continue
            v = ws.cell(r, c).value
            nxt_lab = hdr[c] if c < max_col else None
            if lab in ("普", "普检"):
                c += 1
                continue
            if nxt_lab in ("折后", "折扣"):
                f = ws.cell(r, c + 1).value
                if v is None and f is not None:
                    final_only.append((r, lab, f))
                if v is not None and f is None:
                    price_only += 1
                for x in (v, f):
                    if isinstance(x, str):
                        strnum += 1
                dv, df = to_decimal(v), to_decimal(f)
                if dv is not None and (dv * 100) % 1 != 0:
                    subcent.append((r, lab, v))
                if df is not None:
                    if (df * 100) % 1 != 0:
                        subcent.append((r, lab + "折后", f))
                    total_final_sum += df
                if dv is not None:
                    total_price_sum += dv
                c += 2
                continue
            c += 1

    print("=" * 66)
    print("sheet:", ws.title)
    print("  无任何项目值的行:", len(no_items), no_items[:6])
    print("  姓名为空的行:", len(name_none), name_none[:10])
    print("  金额为空的行:", len(amt_none), amt_none[:10])
    print("  只有折后无原价:", len(final_only), final_only[:6])
    print("  只有原价无折后:", price_only)
    print("  分位以下零头(3位小数):", len(subcent), subcent[:8])
    print("  字符串数字单元格:", strnum)
    print("  折后列合计(元):", total_final_sum)
    print("  原价列合计(元):", total_price_sum)
