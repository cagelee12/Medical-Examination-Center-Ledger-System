from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .constants import CHANNELS, EXPORT_LAYOUT, TEMPLATE_HEADERS


HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
BODY_FONT = Font(name="宋体", size=11)
THIN_BORDER = Border(
    left=Side(style="thin", color="D9E2F3"),
    right=Side(style="thin", color="D9E2F3"),
    top=Side(style="thin", color="D9E2F3"),
    bottom=Side(style="thin", color="D9E2F3"),
)


BODY_ALIGNMENT = Alignment(horizontal="center", vertical="center")


def _apply_column_styles(worksheet, col_count, number_formats=None):
    """按列统一套用正文样式，而不是逐格设置。

    openpyxl 每次样式赋值都会做去重与哈希，2000+ 行 × 几十列时逐格设置会拖到 30 秒以上；
    列级样式每列只需设置一次，视觉效果一致。数字格式另外在写入单元格时单独设置，
    避免依赖列样式的兼容性。
    """
    for col in range(1, col_count + 1):
        dimension = worksheet.column_dimensions[get_column_letter(col)]
        dimension.font = BODY_FONT
        dimension.border = THIN_BORDER
        dimension.alignment = BODY_ALIGNMENT
    for col, fmt in (number_formats or {}).items():
        worksheet.column_dimensions[get_column_letter(col)].number_format = fmt


def _build_dynamic_layout(database, records):
    """固定 26 项使用模板列位；自定义项目按创建顺序追加在原 55 列之后。"""
    items = database.get_items()
    layout = dict(EXPORT_LAYOUT)
    headers = list(TEMPLATE_HEADERS)
    next_col = len(TEMPLATE_HEADERS) + 1
    for item in items:
        if item["code"] in layout:
            continue
        layout[item["code"]] = (next_col, next_col + 1, "final")
        headers.append(f'{item["name"]}原价')
        headers.append("折后")
        next_col += 2

    # 兼容极旧数据中项目表缺失但历史明细仍存在的项目，避免导出中断。
    known_codes = set(layout)
    seen_missing = []
    for record in records:
        for line in record["items"]:
            code = line["item_code"]
            if code not in known_codes and code not in seen_missing:
                seen_missing.append(code)
                layout[code] = (next_col, next_col + 1, "final")
                headers.append(f'{line["item_name"]}原价')
                headers.append("折后")
                next_col += 2
    return headers, layout


def _build_sheet_names(database, records):
    """固定 5 类始终导出；自定义类型启用时导出，停用但仍有记录时也保留。"""
    used_channels = {record["channel"] for record in records}
    names = list(CHANNELS)
    for channel in database.get_channels():
        if channel["name"] in names:
            continue
        if channel["enabled"] or channel["name"] in used_channels:
            names.append(channel["name"])
    for name in sorted(used_channels - set(names)):
        names.append(name)
    return names


def export_stats_excel(database, destination, start_date="", end_date="", channel=""):
    """导出统计结果：各项目汇总 + 按月汇总两个工作表。"""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    items = database.stats_by_item(start_date, end_date, channel)
    months = database.stats_by_month(start_date, end_date, channel)
    totals = database.stats_totals(start_date, end_date, channel)

    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("各项目汇总")
    headers = ("项目", "笔数", "数量合计", "项目原价合计（元）", "返款合计（元）")
    _write_header(ws, headers)
    _apply_column_styles(ws, len(headers), {4: "#,##0.00", 5: "#,##0.00"})
    for row_index, data in enumerate(items, start=2):
        _write_row(ws, row_index, (
            data["item_name"], data["record_count"], data["total_quantity"],
            data["total_price_cents"] / 100, data["total_refund_cents"] / 100,
        ), {4: "#,##0.00", 5: "#,##0.00"})
    last = len(items) + 2
    _write_row(ws, last, (
        "合计", totals["record_count"], totals["total_quantity"],
        totals["total_price_cents"] / 100, totals["total_refund_cents"] / 100,
    ), {4: "#,##0.00", 5: "#,##0.00"})

    ws2 = wb.create_sheet("按月汇总")
    _write_header(ws2, ("月份", "笔数", "项目原价合计（元）", "返款合计（元）"))
    _apply_column_styles(ws2, 4, {3: "#,##0.00", 4: "#,##0.00"})
    for row_index, data in enumerate(months, start=2):
        _write_row(ws2, row_index, (
            data["month"], data["record_count"],
            data["total_price_cents"] / 100, data["total_refund_cents"] / 100,
        ), {3: "#,##0.00", 4: "#,##0.00"})

    ws3 = wb.create_sheet("项目明细")
    _write_header(ws3, ("项目", "日期", "台账类型", "单位", "姓名", "数量", "单价（元）", "每份返款（元）", "返款合计（元）"))
    _apply_column_styles(ws3, 9, {7: "#,##0.00", 8: "#,##0.00", 9: "#,##0.00"})
    row_index = 2
    for data in items:
        for line in database.stats_item_details(data["item_code"], start_date, end_date, channel):
            _write_row(ws3, row_index, (
                data["item_name"], line["record_date"], line["channel"], line["unit"], line["person_name"],
                line["quantity"], line["unit_price_cents"] / 100,
                line["refund_cents"] / 100, line["final_amount_cents"] / 100,
            ), {7: "#,##0.00", 8: "#,##0.00", 9: "#,##0.00"})
            row_index += 1

    wb.save(destination)
    return len(items)


def _write_header(worksheet, headers):
    for col, header in enumerate(headers, 1):
        cell = worksheet.cell(1, col, header)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = THIN_BORDER
        worksheet.column_dimensions[get_column_letter(col)].width = 16


def _write_cell(worksheet, row_index, col, value, number_format=None):
    """写入单元格并套用正文样式。

    注意：单元格一旦有自己的样式（哪怕只是数字格式），就会整体覆盖列样式，
    所以这里必须把字体/边框/对齐一起写上，否则有数字的格子会丢掉边框和居中。
    """
    cell = worksheet.cell(row_index, col, value)
    cell.font = BODY_FONT
    cell.border = THIN_BORDER
    cell.alignment = BODY_ALIGNMENT
    if number_format:
        cell.number_format = number_format
    return cell


def _write_row(worksheet, row_index, values, number_formats=None):
    """写一行：需要数字格式的列单独套单元格样式，其余列沿用列样式。"""
    for col, value in enumerate(values, 1):
        fmt = (number_formats or {}).get(col)
        if fmt:
            _write_cell(worksheet, row_index, col, value, fmt)
        else:
            worksheet.cell(row_index, col, value)


def export_excel(database, destination, keyword="", channel="", start_date="", end_date=""):
    """按原模板 5 个工作表和 55 列结构导出；自定义类型和项目自动追加。"""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    records = database.get_records_with_items(keyword, channel, start_date, end_date)
    records.sort(key=lambda row: (row["record_date"], row["id"]))
    headers, layout = _build_dynamic_layout(database, records)
    sheet_names = _build_sheet_names(database, records)
    column_formats = {1: "yyyy-mm-dd", 4: "#,##0.00"}
    for original_col, second_col, _mode in layout.values():
        if second_col is None:
            continue  # 普检列存的是人数，不套金额格式
        column_formats[original_col] = "#,##0.00"
        column_formats[second_col] = "#,##0.00"

    wb = Workbook()
    wb.remove(wb.active)
    row_by_channel = {name: 2 for name in sheet_names}
    sheets = {}

    for sheet_name in sheet_names:
        ws = wb.create_sheet(sheet_name)
        sheets[sheet_name] = ws
        ws.sheet_view.showGridLines = False
        ws.freeze_panes = "A2"
        ws.row_dimensions[1].height = 32
        for col, header in enumerate(headers, 1):
            cell = ws.cell(1, col, header)
            cell.fill = HEADER_FILL
            cell.font = HEADER_FONT
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = THIN_BORDER
            ws.column_dimensions[get_column_letter(col)].width = 13
        for col in (1, 2, 3):
            ws.column_dimensions[get_column_letter(col)].width = 16
        ws.column_dimensions["D"].width = 14
        # 口径提示：D 列沿用原模板“金额”表头，但写入的是返款合计，避免对账时误读
        ws["D1"].comment = Comment(
            "本列是返款合计（付给检查科室的金额），不是原表手工记录的收费金额。", "体检中心台账")
        _apply_column_styles(ws, len(headers), column_formats)

    for record in records:
        channel_name = record["channel"]
        if channel_name not in sheets:
            ws = wb.create_sheet(channel_name)
            sheets[channel_name] = ws
            row_by_channel[channel_name] = 2
            _apply_column_styles(ws, len(headers), column_formats)
        ws = sheets[channel_name]
        row_index = row_by_channel[channel_name]
        row_by_channel[channel_name] += 1
        _write_cell(ws, row_index, 1, date.fromisoformat(record["record_date"]), "yyyy-mm-dd")
        _write_cell(ws, row_index, 2, record["unit"])
        _write_cell(ws, row_index, 3, record["name"])
        _write_cell(ws, row_index, 4, record["total_cents"] / 100, "#,##0.00")

        detail_items = record["items"]
        # 同一项目可能有多行（彩超按部位、化验按组套，价格各不相同），
        # 导出表是"一个项目一列"，必须先按项目汇总再写，否则后一行会覆盖前一行。
        buckets = {}
        for line in detail_items:
            bucket = buckets.setdefault(
                line["item_code"], {"quantity": 0, "gross_cents": 0, "final_cents": 0})
            bucket["quantity"] += line["quantity"]
            bucket["gross_cents"] += line["unit_price_cents"] * line["quantity"]
            bucket["final_cents"] += line["final_amount_cents"]
        for code, bucket in buckets.items():
            original_col, second_col, mode = layout[code]
            if second_col is None:
                # 模板中"普检"列记录的是人数/次数（数量），不是金额
                _write_cell(ws, row_index, original_col, bucket["quantity"])
                continue
            _write_cell(ws, row_index, original_col, bucket["gross_cents"] / 100, "#,##0.00")
            if mode == "refund":
                # 原"折扣"列改为导出每份返款金额（元）。多行不同价时写等价单价
                # （总返款 ÷ 总数量）：单行结果与原值一致，乘数量仍能还原折后金额。
                per_cents = (bucket["final_cents"] / bucket["quantity"]) if bucket["quantity"] else 0
                _write_cell(ws, row_index, second_col, per_cents / 100, "#,##0.00")
            else:
                _write_cell(ws, row_index, second_col, bucket["final_cents"] / 100, "#,##0.00")

    last_col = get_column_letter(len(headers))
    for sheet_name, ws in sheets.items():
        last_row = max(1, row_by_channel[sheet_name] - 1)
        ws.auto_filter.ref = f"A1:{last_col}{last_row}"
        ws.print_title_rows = "1:1"
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.sheet_properties.pageSetUpPr.fitToPage = True

    wb.save(destination)
    return len(records)
