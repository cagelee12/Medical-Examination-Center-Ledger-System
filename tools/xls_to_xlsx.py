# -*- coding: utf-8 -*-
"""把老式 .xls 转成 .xlsx（仅取值，不保留格式），供导入器读取。

用法：python tools/xls_to_xlsx.py 输入.xls 输出.xlsx
"""
import sys
from pathlib import Path

import openpyxl
import xlrd
from xlrd import xldate


def convert(src, dst):
    book = xlrd.open_workbook(src, formatting_info=False)
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for sheet in book.sheets():
        ws = wb.create_sheet(sheet.name[:31])
        for r in range(sheet.nrows):
            row = []
            for c in range(sheet.ncols):
                cell = sheet.cell(r, c)
                value = cell.value
                if cell.ctype == xlrd.XL_CELL_DATE:
                    value = xldate.xldate_as_datetime(value, book.datemode)
                elif cell.ctype == xlrd.XL_CELL_EMPTY:
                    value = None
                elif isinstance(value, str):
                    value = value.strip() or None
                row.append(value)
            ws.append(row)
    wb.save(dst)
    return [(s.name, s.nrows, s.ncols) for s in book.sheets()]


if __name__ == "__main__":
    info = convert(Path(sys.argv[1]), Path(sys.argv[2]))
    for name, rows, cols in info:
        print(f"{name}: {rows} 行 × {cols} 列")
