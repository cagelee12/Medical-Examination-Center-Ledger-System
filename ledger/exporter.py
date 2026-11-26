from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .constants import CHANNELS, EXPORT_LAYOUT, TEMPLATE_HEADERS
from .database import normalize_channel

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
    """固定 5 类始终导出；自定义类型启用时导出，停用但仍有记录时也保留。

    名字必须与记录循环里用的是同一个口径（归一化 + 空类型→「未分类」），
    否则这里会按空串建一张 openpyxl 自动改名的 `Sheet` 表，而记录循环又去
    "现场"建一张「未分类」——后者只有数据没有表头。
    """
    used_channels = {normalize_channel(record["channel"]) or "未分类" for record in records}
    names = list(CHANNELS)
    for channel in database.get_channels():
        # 字典里的名字也归一化：残留空格的类型会另建一张 `'周末团检 '` 空表，
        # 而记录循环给的是干净名字，两边对不上。
        name = normalize_channel(channel["name"])
        # 归一化后为空的名字不能用：openpyxl 会把空表名自动改成 `Sheet`，
        # 又变成一张莫名其妙的空表。
        if not name or name in names:
            continue
        if channel["enabled"] or name in used_channels:
            names.append(name)
    for name in sorted(used_channels - set(names)):
        names.append(name)
    return names


def _init_detail_sheet(worksheet, headers, column_formats):
    """明细表统一的表头、冻结行、列宽与样式。

    建表有两处来源（预设表名 / 记录里冒出的新类型），两处必须走同一个函数——
    以前"现场建表"那处只套了样式没写表头，导出的「未分类」表整行空着、数据从第 2 行开始。
    """
    worksheet.sheet_view.showGridLines = False
    worksheet.freeze_panes = "A2"
    worksheet.row_dimensions[1].height = 32
    for col, header in enumerate(headers, 1):
        cell = worksheet.cell(1, col, header)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER
        worksheet.column_dimensions[get_column_letter(col)].width = 13
    for col in (1, 2, 3):
        worksheet.column_dimensions[get_column_letter(col)].width = 16
    worksheet.column_dimensions["D"].width = 14
    _apply_column_styles(worksheet, len(headers), column_formats)


def export_stats_excel(database, destination, start_date="", end_date="", channel=""):
    """导出统计结果：各项目汇总 + 按月汇总，与统计页同一套数。

    口径与页面一致（2026-11-15 定稿）：实收是整单的钱，只出现在按月汇总与合计；
    项目层只有笔数 / 数量 / 折后。不再导出"项目明细"，也不再导出分摊到项目的实收——
    那份数不是真实收入。
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    overview = database.stats_charge_overview(start_date, end_date, channel)
    items = overview["items"]
    months = overview["months"]
    totals = overview["totals"]

    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("各项目汇总")
    headers = ("项目", "笔数", "数量合计", "折后合计（元）")
    _write_header(ws, headers)
    _apply_column_styles(ws, len(headers), {4: "#,##0.00"})
    for row_index, data in enumerate(items, start=2):
        _write_row(ws, row_index, (
            data["item_name"], data["record_count"], data["total_quantity"],
            data["final_cents"] / 100,
        ), {4: "#,##0.00"})
    _write_row(ws, len(items) + 2, (
        "合计", totals["record_count"], totals["total_quantity"],
        totals["final_cents"] / 100,
    ), {4: "#,##0.00"})

    ws2 = wb.create_sheet("按月汇总")
    _write_header(ws2, ("月份", "笔数", "实收合计（元）", "折后合计（元）"))
    _apply_column_styles(ws2, 4, {3: "#,##0.00", 4: "#,##0.00"})
    for row_index, data in enumerate(months, start=2):
        _write_row(ws2, row_index, (
            data["month"], data["record_count"],
            data["charge_cents"] / 100, data["final_cents"] / 100,
        ), {3: "#,##0.00", 4: "#,##0.00"})
    _write_row(ws2, len(months) + 2, (
        "合计", totals["record_count"],
        totals["charge_cents"] / 100, totals["final_cents"] / 100,
    ), {3: "#,##0.00", 4: "#,##0.00"})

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
        _init_detail_sheet(ws, headers, column_formats)

    for record in records:
        # 工作表名按归一化后的类型名建：历史数据里带尾随空格的类型会另开一张
        # `'下午前台 '` 表，Excel 打开时容易提示修复；空类型统一归到「未分类」，
        # 不能让它变成一张叫 Sheet 的无名表。
        channel_name = normalize_channel(record["channel"]) or "未分类"
        if channel_name not in sheets:
            ws = wb.create_sheet(channel_name)
            sheets[channel_name] = ws
            row_by_channel[channel_name] = 2
            _init_detail_sheet(ws, headers, column_formats)
        ws = sheets[channel_name]
        row_index = row_by_channel[channel_name]
        row_by_channel[channel_name] += 1
        detail_items = record["items"]
        # 「金额」= 这一单的实收，直接取数据层算好的 real_cents。
        # 这里**不准**再自己判断一遍：导出的金额必须和查询页「实收」、统计页
        # 「实收合计」、账目自检逐笔金额完全一致，否则财务对着两张表就得错账。
        # 口径的唯一实现是 database.resolve_charge_cents / charge_from_lines。
        amount_cents = int(record["real_cents"])
        _write_cell(ws, row_index, 1, date.fromisoformat(record["record_date"]), "yyyy-mm-dd")
        # 手工台账里「单位」这一栏填的就是套餐名（散客做健康证，单位栏写"健康证"）。
        # 系统里单位可以留空、套餐单独存，所以导出时单位为空就用套餐名顶上；
        # 两者都有时写单位（套餐在项目列里能看出来）。
        unit_text = (record["unit"] or "").strip()
        package_text = (record.get("package_name") or "").strip()
        _write_cell(ws, row_index, 2, unit_text or package_text)
        _write_cell(ws, row_index, 3, record["name"])
        _write_cell(ws, row_index, 4, amount_cents / 100, "#,##0.00")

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
            # 「折后」列写这条明细给检查科室的金额（人工填写的诊断费/返款）。
            # v1.12 起不再反算"每份返款"，折后就是人填多少写多少。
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
