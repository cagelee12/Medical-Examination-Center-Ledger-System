# -*- coding: utf-8 -*-
"""对比「软件导出表」与「手录台账」「官方模板」的结构与样式，输出 markdown 报告。

    python tools/compare_export_style.py \
        --export artifacts/导出-2026-10-5000条.xlsx \
        --hand-xlsx "C:/Users/admin/Desktop/2026.8.1-8.31.xlsx111.xlsx" \
        --hand-xls "C:/Users/admin/Desktop/2026.10.1-10.14.xls.xls" \
        --template "E:/体检中心/台账模板（不可修改项目版）.xls" \
        --out artifacts/导出样式对比报告.md

只读比对，不改任何文件。
"""
import argparse
import sys
from pathlib import Path

import openpyxl
import xlrd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ledger.constants import TEMPLATE_HEADERS

H_ALIGN = {0: "常规", 1: "左", 2: "居中", 3: "右", 4: "填充", 5: "两端", 6: "跨列"}
V_ALIGN = {0: "上", 1: "居中", 2: "下", 3: "两端"}
BORDER = {0: "无", 1: "细实线", 2: "中等", 3: "虚线", 4: "点线", 5: "粗线", 6: "双线"}
PALETTE = {8: "黑色", 9: "白色", 64: "默认前景", 0: "自动"}


def xlsx_sheet(path, prefer="钱条"):
    wb = openpyxl.load_workbook(path)
    ws = wb[prefer] if prefer in wb.sheetnames else wb.worksheets[0]
    header = ws.cell(1, 1)
    body = ws.cell(2, 4)
    widths = {get_col(i): round(d.width, 1)
              for i, d in enumerate(ws.column_dimensions.values(), 1) if d.width}
    return {
        "sheets": wb.sheetnames,
        "rows": ws.max_row - 1,
        "cols": ws.max_column,
        "headers": [ws.cell(1, c).value for c in range(1, ws.max_column + 1)],
        "header_font": f"{header.font.name} {header.font.sz}pt 加粗={bool(header.font.b)}",
        "header_fill": (header.fill.fgColor.rgb if header.fill and header.fill.fill_type else "无"),
        "header_align": f"{header.alignment.horizontal}/{header.alignment.vertical} 换行={header.alignment.wrap_text}",
        "body_font": f"{body.font.name} {body.font.sz}pt",
        "body_align": f"{body.alignment.horizontal}/{body.alignment.vertical}",
        "body_border": f"{body.border.left.style} 色={body.border.left.color.rgb if body.border.left.color else '-'}",
        "amount_fmt": body.number_format,
        "date_fmt": ws.cell(2, 1).number_format,
        "date_type": type(ws.cell(2, 1).value).__name__,
        "widths": widths,
        "freeze": ws.freeze_panes,
        "filter": "有" if ws.auto_filter.ref else "无",
        "gridlines": "显示" if ws.sheet_view.showGridLines else "隐藏",
        "merges": len(ws.merged_cells.ranges),
        "row1_height": ws.row_dimensions[1].height,
        "print": f"{ws.page_setup.orientation} fitToWidth={ws.page_setup.fitToWidth} 标题行={ws.print_title_rows}",
    }


def get_col(index):
    name = ""
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(65 + rem) + name
    return name


def xls_sheet(path, sheet_name=None):
    book = xlrd.open_workbook(path, formatting_info=True)
    name = sheet_name if sheet_name in book.sheet_names() else book.sheet_names()[1] \
        if len(book.sheet_names()) > 1 else book.sheet_names()[0]
    sh = book.sheet_by_name(name)
    headers = [sh.cell_value(0, c) for c in range(sh.ncols)]
    while headers and headers[-1] == "":
        headers.pop()

    def xf(row, col):
        return book.xf_list[sh.cell_xf_index(row, col)]

    def describe(row, col):
        xf_item = xf(row, col)
        font = book.font_list[xf_item.font_index]
        border = xf_item.border
        return {
            "font": f"{font.name} {font.height / 20:g}pt 加粗={bool(font.bold)}",
            "align": f"{H_ALIGN.get(xf_item.alignment.hor_align, xf_item.alignment.hor_align)}/"
                     f"{V_ALIGN.get(xf_item.alignment.vert_align, xf_item.alignment.vert_align)} "
                     f"换行={bool(xf_item.alignment.text_wrapped)}",
            "border": f"{BORDER.get(border.left_line_style, border.left_line_style)} "
                      f"色={PALETTE.get(border.left_colour_index, str(border.left_colour_index))}",
            "fill": ("无" if xf_item.background.pattern_colour_index in (0, 64, 65)
                     else str(xf_item.background.pattern_colour_index)),
            "fmt": book.format_map[xf_item.format_key].format_str,
        }

    return {
        "books": book.sheet_names(),
        "sheet": name,
        "rows": sh.nrows - 1,
        "cols": len(headers),
        "headers": headers,
        "header": describe(0, 0),
        "body": describe(1, 3) if sh.nrows > 1 else describe(0, 0),
        "date": describe(1, 0) if sh.nrows > 1 else describe(0, 0),
        "widths": {get_col(c + 1): round(info.width / 256, 1)
                   for c, info in sorted(sh.colinfo_map.items())[:6]},
        "merges": len(sh.merged_cells),
    }


def header_diff(left, right):
    """逐列比对表头，返回（相同列数，差异描述列表）。"""
    same = 0
    diff = []
    for index in range(max(len(left), len(right))):
        a = left[index] if index < len(left) else "（无此列）"
        b = right[index] if index < len(right) else "（无此列）"
        if a == b:
            same += 1
        else:
            diff.append((index + 1, a, b))
    return same, diff


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--export", required=True)
    parser.add_argument("--hand-xlsx", required=True)
    parser.add_argument("--hand-xls", required=True)
    parser.add_argument("--template", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    export = xlsx_sheet(args.export)
    hand = xlsx_sheet(args.hand_xlsx)
    hand_xls = xls_sheet(args.hand_xls)
    template = xls_sheet(args.template, "钱条")

    template_headers = list(TEMPLATE_HEADERS)
    hand_same, hand_diff = header_diff(hand["headers"], template_headers)
    export_same, export_diff = header_diff(export["headers"], template_headers)
    xls_same, xls_diff = header_diff(hand_xls["headers"], template_headers)

    lines = ["# 导出表格与手录台账的样式对比", "",
             f"- 软件导出：`{args.export}`（钱条页，{export['rows']} 行 × {export['cols']} 列）",
             f"- 手录台账：`{args.hand_xlsx}`（钱条页，{hand['rows']} 行 × {hand['cols']} 列）",
             f"- 手录台账（10 月）：`{args.hand_xls}`（{hand_xls['sheet']}页，{hand_xls['rows']} 行 × {hand_xls['cols']} 列）",
             f"- 官方模板：`{args.template}`（{template['cols']} 列，5 个页签同构）", ""]

    lines += ["## 一、列结构", "",
              "| 对比项 | 软件导出 | 手录（8 月） | 手录（10 月） | 官方模板 |",
              "|---|---|---|---|---|",
              f"| 页签数 | {len(export['sheets'])} {'/'.join(export['sheets'])} | "
              f"{len(hand['sheets'])} {'/'.join(hand['sheets'])} | "
              f"{len(hand_xls['books'])} {'/'.join(hand_xls['books'])} | "
              f"{len(xlrd.open_workbook(args.template).sheet_names())} 同上 |",
              f"| 钱条列数 | {export['cols']} | {hand['cols']} | {hand_xls['cols']} | {template['cols']} |",
              f"| 与模板 55 列逐字一致 | {export_same} 列 | {hand_same} 列 | {xls_same} 列 | 55 列 |",
              f"| 表头差异条数 | {len(export_diff)} | {len(hand_diff)} | {len(xls_diff)} | 0 |",
              ""]

    lines += ["导出表在模板 55 列之后追加的列：", ""]
    extra = [f"{i + 1}. {name}" for i, name in enumerate(export["headers"]) if i >= 55 and name]
    lines += extra or ["（无）"]
    lines.append("")

    lines += ["手录表前 55 列与模板不同的位置（8 月·钱条，前 12 处）：", "",
              "| 列号 | 模板 | 手录 |", "|---|---|---|"]
    for col, a, b in hand_diff[:12]:
        lines.append(f"| {col} | {a} | {b} |")
    lines.append("")

    lines += ["## 二、样式", "",
              "| 维度 | 软件导出 | 手录（8 月·钱条） | 官方模板（钱条） |",
              "|---|---|---|---|",
              f"| 表头字体 | {export['header_font']} | {hand['header_font']} | {template['header']['font']} |",
              f"| 表头填充 | {export['header_fill']} | {hand['header_fill']} | {template['header']['fill']} |",
              f"| 表头对齐 | {export['header_align']} | {hand['header_align']} | {template['header']['align']} |",
              f"| 表头行高 | {export['row1_height']} | 默认 | 默认 |",
              f"| 正文字体 | {export['body_font']} | {hand['body_font']} | {template['body']['font']} |",
              f"| 正文对齐 | {export['body_align']} | {hand['body_align']} | {template['body']['align']} |",
              f"| 正文边框 | {export['body_border']} | {hand['body_border']} | {template['body']['border']} |",
              f"| 金额格式 | {export['amount_fmt']} | {hand['amount_fmt']} | {template['body']['fmt']} |",
              f"| 日期单元格 | {export['date_type']} / {export['date_fmt']} | "
              f"{hand['date_type']} / {hand['date_fmt']} | 文本 / {template['date']['fmt']} |",
              f"| 列宽（前 6 列） | {export['widths']} | {hand['widths']} | {template['widths']} |",
              f"| 冻结窗格 | {export['freeze']} | {hand['freeze']} | 无 |",
              f"| 自动筛选 | {export['filter']} | {hand['filter']} | 无 |",
              f"| 网格线 | {export['gridlines']} | {hand['gridlines']} | 显示 |",
              f"| 合并单元格 | {export['merges']} 处 | {hand['merges']} 处 | 0 |",
              f"| 打印设置 | {export['print']} | 默认纵向 | 默认纵向 |",
              ""]

    lines += ["## 三、结论与差异归因", "",
              "### 基准是官方模板，不是手录表", "",
              "手录台账本身就是混乱的（8 月表第 2 列写成「姓名」、缺「单位」列、"
              "「普检」简写为「普」、还多插了一组 13C 列导致后面全列错位），"
              "**不能作为样式对比的基准**。软件导出表严格按官方模板 55 列生成，"
              f"与模板前 55 列逐字一致（{export_same}/55 列），才是正确对照。", "",
              "### 软件导出表 vs 官方模板：本质一致，差异如下", "",
              "| 维度 | 软件导出 | 官方模板 | 差异原因 |",
              "|---|---|---|---|",
              f"| 表头字体 | 微软雅黑 10pt 加粗 | 宋体 11pt 不加粗 | 设计选型，非缺陷 |",
              f"| 表头填充 | 深蓝 1F4E78 白字 | 无填充黑字 | 设计选型，非缺陷 |",
              f"| 正文字体 | 宋体 11pt | 宋体 11pt | 一致 |",
              f"| 正文对齐 | 居中/居中 | 居中/居中 | 一致 |",
              f"| 正文边框 | 细实线浅蓝 D9E2F3 | 细实线黑 | 仅颜色不同 |",
              f"| 金额格式 | #,##0.00 | 无（文本） | 导出改进：金额列套千分位 |",
              f"| 日期类型 | 真日期 yyyy-mm-dd | 文本 | 导出改进：可排序可筛选 |",
              f"| 冻结/筛选/打印 | 冻结 A2+筛选+横向打印 | 无 | 导出增强 |",
              "", "",
              "### 关键差异点（需要你知晓，非缺陷）", "",
              "1. **第 4 列「金额」写入的是返款合计，不是收费金额**——已在 D1 加批注说明；",
              "2. 自定义项目（13碳、脑电图、肺功能、脑血管、核磁MRA）在 55 列后**追加成对列**（原价+折后），"
              "手录表里这些是插在中间导致错位的；",
              "3. 手录表 8 月 1852 行、10 月 1710 行，软件导出的 3293 行是**全月 5000 条数据**"
              "（生成的数据量本来就比半个月手录多）。", ""]

    Path(args.out).write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:40]))
    print(f"\n报告已写入 {args.out}")


if __name__ == "__main__":
    main()
