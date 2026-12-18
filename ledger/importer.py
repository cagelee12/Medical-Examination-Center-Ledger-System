# -*- coding: utf-8 -*-
"""把 Excel 台账工作簿导入台账数据库。

金额类数据的处理原则（本文件的硬约束）
------------------------------------
1. 金额类字段与记录**不得跳过**。解析不出金额的行不是丢弃，而是标记
   REVIEW 后仍然入账（check_status='pending'），金额在批次里单列。
2. 只有"不是业务行"的才拒绝入库：合计行、完全重复行、无可用日期。
   拒绝的金额也逐笔记账，保证 原始合计 = 采纳 + 待查 + 剔除 + 差额 闭合。
3. 所有派生金额自动计算，不从单元格里"抄"：返款合计 = 每份返款 × 数量，
   记录合计 = Σ 返款合计。抄写与计算不一致时报告差异，不静默取其一。
4. 每一行都留原始行号与原始单元格值，出了问题能回到 Excel 的那一行。

兼容的真实脏数据形态
------------------
- 各工作表列布局不一致（单位刷卡 58 列，其余 60 列）
- 项目名称与软件内置名称不一致（"普" vs "普检"、"2楼多普勒" vs "多普勒"…）
- 日期列混着编号/套餐名（"8.1B53173-1"）、日期留空（合并单元格/省略）
- Excel 把 "8.10" 当数字存成 8.1，造成日期回跳
- 日期写成 "2026.9.4" 带年份前缀
- 数字存成文本（"94.5"）、分位以下零头（12.672 元）
- 只有"金额"没有项目明细的流水行（挂到「未分类」，金额不丢）

写入方式：先整体解析，再单事务批量写库，失败时整个事务回滚。
"""
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import openpyxl

from . import money_guard as mg
from .database import charge_from_lines, normalize_channel

# 真实表头标签 -> 软件项目代码（"custom:名字" 表示自动新建自定义项目）
LABEL_ALIAS = {
    "普": "general",
    "普检": "general",
    "眼底检查": "eye",
    "14C原价": "c14",
    "13C原价": "c13",
    "13碳（消1）": "c13",
    "化验原价": "lab",
    "化验": "lab",
    "彩超原价": "ultrasound",
    "彩超": "ultrasound",
    "心电图原价": "ecg",
    "心电图": "ecg",
    "CT 4楼": "ct4",
    "核磁原价": "mri",
    "核磁": "mri",
    "胸片原价": "chest",
    "胸片": "chest",
    "乳腺钼靶": "mammography",
    "数字钼靶": "mammography",
    "TCT": "tct",
    "HPV": "hpv",
    "血库原价": "blood",
    "血库": "blood",
    "病理原价": "pathology",
    "病理": "pathology",
    "电测听": "hearing",
    "2楼多普勒": "doppler",
    "多普勒": "doppler",
    "动脉": "artery",
    "骨密度": "bone",
    "糖尿病": "diabetes",
    "无痛胃镜": "gastroscopy",
    "无痛肠镜": "colonoscopy",
    "无痛肠镜（不带药）": "colonoscopy",
    "动态心电图": "holter",
    "DR": "dr",
    "CT1楼": "ct1",
    # 以下为软件固定 26 项之外、真实台账里出现的项目，导入时自动新建自定义项目
    "宫涂原价": "custom:宫涂",
    "宫涂": "custom:宫涂",
    "普通胃镜": "custom:普通胃镜",
    "普通肠镜": "custom:普通肠镜",
    "脑电图": "custom:脑电图",
    "256层CT": "custom:256CT",
    "256CT": "custom:256CT",
    "肺功能": "custom:肺功能",
    "心肺运动": "custom:心肺运动",
    "肛门镜": "custom:肛门镜",
}

# 日期列里可识别的 "月.日" 前缀，如 "8.1B53173-1"、"8.13 B5370-3"、"8.17暑期特惠*成人女"
DATE_PREFIX = re.compile(r"^\s*(\d{1,2})\s*[.．/月\-]\s*(\d{1,2})")
# 带年份前缀的 "2026.9.4" / "2026-9-4" / "2026年9月4日"
DATE_FULL = re.compile(r"^\s*(\d{4})\s*[.．/年\-]\s*(\d{1,2})\s*[.．/月\-]\s*(\d{1,2})")
MONTH_DAY = re.compile(r"^\s*(\d{1,2})[.．/](\d{1,2})\s*$")

UNCLASSIFIED_NAME = "未分类"


@dataclass
class ImportReport:
    sheet: str
    batch_id: int = 0
    rows_total: int = 0
    rows_imported: int = 0          # 实际入库行（采纳 + 待查）
    rows_accepted: int = 0
    rows_pending: int = 0
    rows_rejected: int = 0
    rows_skipped_no_item: int = 0   # 整行没有任何金额（纯空行）
    rows_skipped_no_name: int = 0
    rows_skipped_no_date: int = 0
    rows_total_line: int = 0        # 合计行
    rows_duplicate: int = 0         # 完全重复行
    date_filled_down: int = 0
    rows_bad_date: int = 0          # 日期格有内容但解析不出、被迫沿用上一行的行数
    date_backjump_fixed: int = 0
    date_ambiguous: int = 0
    string_numbers_coerced: int = 0
    subcent_rounded: int = 0
    subcent_drift_cents: Decimal = Decimal(0)
    percent_cells: int = 0
    merged_name_filled: int = 0
    rows_skipped_duplicate: int = 0
    excel_final_sum_cents: int = 0   # 入账金额（采纳 + 待查）
    accepted_cents: int = 0
    pending_cents: int = 0
    rejected_cents: int = 0
    control_cents: int = 0
    diff_cents: int = 0
    source_detail_cents: int = 0     # 源表合法明细行金额之和（解析时逐行累计，不含合计行）
    total_line_cents: int = 0        # 源表合计行金额之和
    closure_diff_cents: int = 0      # 恒等式残差，正常应为 0
    price_missing_cells: int = 0     # 只记了返款没记收费单价的格子数（不逐条建单）
    status: str = "OPEN"
    date_min: str = ""
    date_max: str = ""
    issues: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def add_issue(self, issue, row_no=0, raw=None, ticket=""):
        issue.row_no = row_no or issue.row_no
        if issue.severity == mg.INFO:
            # INFO 只计数，不建问题单：整表普遍不记原价，逐行建单会淹没真正的问题
            if issue.code == "PRICE_MISSING":
                self.price_missing_cells += 1
            return
        self.issues.append({
            "sheet": self.sheet, "row_no": issue.row_no, "severity": issue.severity,
            "code": issue.code, "title": issue.title, "message": issue.message,
            "amount_cents": issue.amount_cents, "raw": raw or issue.raw or {},
        })
        self.warnings.append(f"第 {issue.row_no} 行 [{issue.title}] {issue.message}{ticket}")

    def issue_count(self, severity=None):
        if severity is None:
            return len(self.issues)
        return sum(1 for it in self.issues if it["severity"] == severity)

    def summary(self):
        return (
            f"[{self.sheet}] 总行 {self.rows_total} → 采纳 {self.rows_accepted}"
            f" / 待查 {self.rows_pending} / 剔除 {self.rows_rejected}；"
            f"金额 采纳 {self.accepted_cents / 100:,.2f}"
            f" / 待查 {self.pending_cents / 100:,.2f}"
            f" / 剔除 {self.rejected_cents / 100:,.2f}"
            f"（合计 {self.excel_final_sum_cents / 100:,.2f}）"
        )


def to_decimal(value):
    """单元格值 -> Decimal；数字存成文本、货币符号等一并兼容。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    if isinstance(value, str):
        text = (value.strip().replace("￥", "").replace("¥", "").replace("元", "")
                .replace("，", ","))
        if "," in text:
            # 逗号只在严格千分位时才是分隔符；"12,5"/"1,2"/"1,23,4" 这类
            # 不能当千分位吞掉（否则 12,5 会静默变 125），交回上层挂待查
            if not re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
                return None
            text = text.replace(",", "")
        if not text:
            return None
        try:
            return Decimal(text)
        except InvalidOperation:
            return None
    return None


def to_cents(value):
    """元 -> 分（ROUND_HALF_UP），返回 (cents 或 None, 是否分位以下舍入, 舍入漂移分)。"""
    d = to_decimal(value)
    if d is None:
        return None, False, Decimal(0)
    exact = d * 100
    cents = int(exact.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    drift = Decimal(cents) - exact
    return cents, exact != cents, drift


def parse_date_cell(value, year):
    """解析日期单元格 -> date 或 None（None 表示沿用上一行的日期）。

    兼容四种形态：真正的日期单元格、"月.日" 前缀文本、
    "2026.9.4" 带年份文本、数字 8.1（Excel 把 "8.10" 当数字存）。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        # Excel 把 "8.10" 当数字 8.1 存；先按字面解析，回跳纠偏在行间进行
        text = format(Decimal(str(value)), "f")
        m = MONTH_DAY.match(text)
        if m:
            month, day = int(m.group(1)), int(m.group(2))
            if 1 <= month <= 12 and 1 <= day <= 31:
                try:
                    return date(year, month, day)
                except ValueError:
                    return None  # 2.30 / 4.31 这类不存在的日期：按无法识别处理，不中断整表导入
        return None
    text = str(value)
    m = DATE_FULL.match(text)
    if m:
        y, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, month, day)
        except ValueError:
            return None
    m = DATE_PREFIX.match(text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            try:
                return date(year, month, day)
            except ValueError:
                return None  # 同上：不存在的日历日期不能抛异常（会中断整表导入）
    return None


def _maybe_backjump(previous, current):
    """previous 之后出现 current，且 current < previous：若 current*10 是合理日期，
    说明 Excel 把 8.10 存成了 8.1，纠偏为 8.10。"""
    if previous is None or current is None:
        return current, False
    if (current.year, current.month) == (previous.year, previous.month):
        if current.day < previous.day:
            fixed_day = current.day * 10
            if fixed_day <= 31 and fixed_day > previous.day:
                return current.replace(day=fixed_day), True
    return current, False


def _clean_label(label):
    if label is None:
        return None
    return str(label).strip()


def _cleanup_created_items(db, created_items):
    """撤回本次导入自动新建、且没有任何明细引用的项目（失败回滚/整表跳过时清场）。

    自动新建写在写库事务之外并已提交，不回滚就会留下孤立项目——
    导出按 items 全量追加列，后续每条导出都会多出无数据的空列。
    """
    if not created_items:
        return
    with db.session() as conn:
        for code in created_items:
            conn.execute(
                "DELETE FROM items WHERE code=? AND NOT EXISTS "
                "(SELECT 1 FROM record_items WHERE item_code=?)", (code, code))


def _ensure_item(db, known_by_name, name, report, created_items=None):
    """取项目代码，没有就建一个（用于「未分类」这类系统项目）。"""
    code = known_by_name.get(name)
    if code:
        return code
    try:
        code = db.add_item(name, 0, 0, 1)
        if created_items is not None:
            created_items.append(code)
        report.warnings.append(f"自动新建自定义项目：{name}")
    except ValueError as exc:
        report.warnings.append(f"无法新建项目 {name}：{exc}")
        return None
    known_by_name[name] = code
    return code


def _resolve_item_code(label, known_by_name, db, report, created_items=None):
    """标签 -> 项目代码；未知项目按名称自动新建自定义项目。"""
    label = _clean_label(label)
    if not label:
        return None
    code = LABEL_ALIAS.get(label)
    if code is None:
        code = known_by_name.get(label)
    if code is None:
        name = label[:-2] if label.endswith("原价") else label
        name = name.strip()
        code = known_by_name.get(name)
        if code is None:
            try:
                code = db.add_item(name, 0, 0, 1)
                if created_items is not None:
                    created_items.append(code)
                report.warnings.append(f"自动新建自定义项目：{name}")
            except ValueError as exc:
                report.warnings.append(f"无法新建项目 {name}：{exc}")
                code = None
        known_by_name[label] = code
        known_by_name[name] = code
        return code
    if code.startswith("custom:"):
        name = code.split(":", 1)[1]
        existing = known_by_name.get(name)
        if existing:
            return existing
        try:
            real_code = db.add_item(name, 0, 0, 1)
            if created_items is not None:
                created_items.append(real_code)
            report.warnings.append(f"自动新建自定义项目：{name}")
        except ValueError as exc:
            report.warnings.append(f"无法新建项目 {name}：{exc}")
            return None
        known_by_name[name] = real_code
        return real_code
    return code


def _sheet_layout(ws):
    """识别工作表布局：返回 (姓名列, 金额列, 首个项目列, 是否有单位列)。"""
    headers = [_clean_label(ws.cell(1, c).value) for c in range(1, 5)]
    if len(headers) >= 3 and headers[1] == "单位":
        return 3, 4, 5, True
    return 2, 3, 4, False


def _row_snapshot(ws, r, max_col, headers):
    """该行非空单元格的原始值，用于问题台账回溯到 Excel 的具体位置。"""
    raw = {}
    for c in range(1, max_col + 1):
        value = ws.cell(r, c).value
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        label = headers[c - 1] or "列"
        key = f"{c}:{label}"
        raw[key] = value.isoformat() if isinstance(value, (datetime, date)) else value
    return raw


def import_sheet(db, ws, year, operator="导入", dedupe=False, source_file=""):
    """导入单个工作表，返回 ImportReport。"""
    # 表名先归一化（去首尾空白、含全角空格与 Tab）：判重和写入都用它，
    # 否则一张叫「下午前台 」的工作表会写进带空格的类型名，跟库里的干净名字对不上。
    channel = normalize_channel(ws.title)
    report = ImportReport(sheet=ws.title)
    max_col = ws.max_column
    max_row = ws.max_row
    headers = [_clean_label(ws.cell(1, c).value) for c in range(1, max_col + 1)]
    name_col, amount_col, first_item_col, has_unit = _sheet_layout(ws)
    known_by_name = {item["name"]: item["code"] for item in db.get_items()}
    report.batch_id = db.create_import_batch(source_file or ws.title, ws.title, year, operator)
    created_items = []  # 本次自动新建的项目代码：失败回滚/整表跳过时要撤回

    # 预解析每列的项目代码（忽略 折后/折扣 附属列与无标签列）
    column_items = {}
    c = first_item_col
    while c <= max_col:
        label = headers[c - 1]
        if not label:
            c += 1
            continue
        if label in ("折后", "折扣"):
            c += 1
            continue
        next_label = headers[c] if c < max_col else None
        if next_label in ("折后", "折扣"):
            code = _resolve_item_code(label, known_by_name, db, report, created_items)
            column_items[c] = (code, c + 1, next_label)
            c += 2
            continue
        if label in ("普", "普检"):
            column_items[c] = ("general", None, None)
            c += 1
            continue
        # 单独一列且不是附属列：当作只有数量的项目
        code = _resolve_item_code(label, known_by_name, db, report, created_items)
        column_items[c] = (code, None, None)
        c += 1

    # 原价列整列基本不填的表，不该逐格报"有金额无单价"
    sparse_price_cols = set()
    for col, (code, final_col, _label) in column_items.items():
        if code is None or final_col is None:
            continue
        filled = sum(1 for rr in range(2, max_row + 1)
                     if ws.cell(rr, col).value not in (None, ""))
        if filled <= max(1, int((max_row - 1) * 0.05)):
            sparse_price_cols.add(col)

    unclassified = _ensure_item(db, known_by_name, UNCLASSIFIED_NAME, report, created_items)

    parsed_rows = []
    rejected = []
    current_date = None
    current_name = None
    running_sum = 0          # 已入账行「折后合计」累计
    running_amount_sum = 0   # 已入账行「金额列」累计（合计行更常在这列做汇总）
    seen_rows = {}           # 行指纹 -> 首次出现的 Excel 行号，用于抓重复粘贴

    for r in range(2, max_row + 1):
        row_values = [ws.cell(r, c).value for c in range(1, max_col + 1)]
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in row_values):
            continue
        report.rows_total += 1
        row_issues = []

        # ---- 日期：解析或沿用上一行；回跳纠偏 ----
        raw_date = ws.cell(r, 1).value
        parsed = parse_date_cell(raw_date, year)
        if raw_date is None or parsed is None:
            if current_date is None:
                report.rows_skipped_no_date += 1
                report.rows_rejected += 1
                # 金额取源表「金额」列（与"只有金额没有项目"行同口径）：
                # 拒绝入库也要逐笔记账，不能记 0 让金额凭空消失
                row_cents = to_cents(ws.cell(r, amount_col).value)[0] or 0
                report.source_detail_cents += row_cents
                report.rejected_cents += row_cents
                report.add_issue(mg.Issue("NO_DATE", r,
                                          f"日期 {raw_date!r} 无法识别且无上一行可沿用",
                                          row_cents),
                                 r, _row_snapshot(ws, r, max_col, headers))
                rejected.append({"row_no": r, "amount_cents": row_cents, "kind": "NO_DATE"})
                continue
            report.date_filled_down += 1
            record_date = current_date
            if raw_date is not None and not (
                    isinstance(raw_date, str) and not raw_date.strip()):
                # 日期格有内容却解析不出：沿用上一行可能归错日期/月份，必须留痕待确认
                report.rows_bad_date += 1
                row_issues.append(mg.Issue(
                    "BAD_DATE", r,
                    f"日期 {raw_date!r} 无法识别，已沿用上一行 {record_date.isoformat()}",
                    0, {"raw_date": str(raw_date)}))
        else:
            record_date, fixed = _maybe_backjump(current_date, parsed)
            if fixed:
                report.date_backjump_fixed += 1
                report.warnings.append(
                    f"第 {r} 行日期 {raw_date!r} 疑似 Excel 把 8.10 存成 8.1，"
                    f"已按 {record_date.isoformat()} 纠正。")
            elif isinstance(raw_date, (int, float)) and record_date.day <= 3:
                # 8.1/8.2/8.3 既可能是当天，也可能是被 Excel 吞掉末位 0 的 8.10/8.20/8.30
                report.date_ambiguous += 1
        current_date = record_date

        # ---- 姓名：合并单元格/留空时沿用上一行 ----
        raw_name = ws.cell(r, name_col).value
        if raw_name is None or not str(raw_name).strip():
            if current_name is None:
                report.rows_skipped_no_name += 1
                report.rows_rejected += 1
                # 同 NO_DATE：被拒行的金额也要逐笔记账，不能记 0
                row_cents = to_cents(ws.cell(r, amount_col).value)[0] or 0
                report.source_detail_cents += row_cents
                report.rejected_cents += row_cents
                report.add_issue(mg.Issue("NO_NAME", r, "姓名为空且无上一行可沿用", row_cents),
                                 r, _row_snapshot(ws, r, max_col, headers))
                rejected.append({"row_no": r, "amount_cents": row_cents, "kind": "NO_NAME"})
                continue
            report.merged_name_filled += 1
            person_name = current_name
        else:
            person_name = str(raw_name).strip()
        current_name = person_name

        unit = ""
        if has_unit:
            unit_value = ws.cell(r, 2).value
            unit = str(unit_value).strip() if unit_value is not None else ""

        # ---- 项目明细：金额格逐格校验，一格都不丢 ----
        items = []
        row_gross = 0
        for col, (code, final_col, final_label) in column_items.items():
            if code is None:
                continue
            value = ws.cell(r, col).value
            final_value = ws.cell(r, final_col).value if final_col else None
            blank_value = value is None or (isinstance(value, str) and not value.strip())
            blank_final = final_value is None or (isinstance(final_value, str) and not final_value.strip())
            if blank_value and blank_final:
                continue  # 该项目本次没做，属于"非金额项为空"，不产生金额
            label_text = headers[col - 1] if col - 1 < len(headers) else ""
            if isinstance(value, str):
                report.string_numbers_coerced += 1
            if isinstance(final_value, str):
                report.string_numbers_coerced += 1
            if final_col is None:
                # 纯数量列（普检）：数量进入金额链路，但表里没有给金额
                qty_decimal = to_decimal(value)
                if qty_decimal is None:
                    row_issues.append(mg.Issue(
                        "NON_NUMERIC", r, f"{label_text}：数量 {value!r} 不是数字", 0,
                        {"raw": str(value)}))
                    continue
                quantity = int(qty_decimal)
                if quantity < 0:
                    row_issues.append(mg.Issue(
                        "NEG_AMOUNT", r, f"{label_text}：数量为负 {quantity}", 0, {}))
                if quantity == 0:
                    continue
                items.append({"code": code, "quantity": quantity, "unit_price_cents": 0,
                              "refund_cents": 0, "final_amount_cents": 0})
                row_issues.append(mg.Issue(
                    "PRICE_MISSING", r, f"{label_text}：只有数量 {quantity}，未记收费单价", 0, {}))
                continue

            price_cents, price_rounded, price_drift = to_cents(value)
            final_cents, final_rounded, final_drift = to_cents(final_value)
            for rounded, drift in ((price_rounded, price_drift), (final_rounded, final_drift)):
                if rounded:
                    report.subcent_rounded += 1
                    report.subcent_drift_cents += drift

            # 血库/病理的"折扣"列既有金额也有可能是真折扣（<=1 视为比例）
            if final_label == "折扣" and final_value is not None and (price_cents or 0) > 0:
                final_decimal = to_decimal(final_value)
                if final_decimal is not None and 0 < final_decimal <= 1:
                    final_cents = int(
                        (Decimal(price_cents) * final_decimal).quantize(
                            Decimal("1"), rounding=ROUND_HALF_UP))
                    report.percent_cells += 1

            # 金额校验：不可解析、负数、返款>收费、缺金额，全部逐条记账
            cell_issues = mg.check_amount(price_cents, final_cents, value, final_value,
                                          row_no=r, label=label_text)
            if col in sparse_price_cols:
                cell_issues = [i for i in cell_issues if i.code != "PRICE_MISSING"]
            for issue in cell_issues:
                row_issues.append(issue)
            if final_cents is None:
                # 金额位确实没有可信数字：保留项目行、记 0，整行标待查，绝不静默丢弃
                items.append({"code": code, "quantity": 1,
                              "unit_price_cents": max(price_cents or 0, 0),
                              "refund_cents": 0, "final_amount_cents": 0})
                continue
            if price_cents is None:
                price_cents = 0
            row_gross += final_cents
            # v1.12：折后列是人工填的诊断费/返款，直接作为这条明细的金额；
            # 每份返款不再有意义（refund_cents 写 0）。
            items.append({"code": code, "quantity": 1,
                          "unit_price_cents": price_cents, "refund_cents": 0,
                          "final_amount_cents": final_cents})

        # ---- 只有金额没有项目：金额挂「未分类」，不许丢 ----
        if not items:
            stray_cents, stray_rounded, stray_drift = to_cents(ws.cell(r, amount_col).value)
            if stray_rounded:
                report.subcent_rounded += 1
                report.subcent_drift_cents += stray_drift
            if stray_cents:
                row_gross += stray_cents
                items.append({"code": unclassified, "quantity": 1,
                              "unit_price_cents": stray_cents, "refund_cents": 0,
                              "final_amount_cents": stray_cents})
                row_issues.append(mg.Issue(
                    "ITEM_MISSING", r,
                    f"有金额 {stray_cents / 100:,.2f} 但认不出项目，已挂「未分类」",
                    stray_cents, {}))
                # 纯金额行的负数也要单独记一笔：金额照入账，但"是冲销还是笔误"
                # 必须由人判断，不能只挂一个"未分类"就算处理过。
                if stray_cents < 0:
                    row_issues.append(mg.Issue(
                        "NEG_AMOUNT", r,
                        f"金额为负 {stray_cents / 100:,.2f}，已挂「未分类」待查",
                        stray_cents, {}))
            elif stray_cents == 0:
                report.rows_skipped_no_item += 1
                report.rows_rejected += 1
                report.add_issue(mg.Issue("EMPTY_ROW", r, "整行没有任何金额，不是记账业务"),
                                 r, _row_snapshot(ws, r, max_col, headers))
                rejected.append({"row_no": r, "amount_cents": 0, "kind": "EMPTY_ROW"})
                continue

        # ---- 合计行：不是业务行，剔除但逐笔记账 ----
        text_cells = [ws.cell(r, 1).value, ws.cell(r, name_col).value]
        if has_unit:
            text_cells.append(ws.cell(r, 2).value)
        name_blank = raw_name is None or not str(raw_name).strip()
        date_blank = raw_date is None or not str(raw_date).strip()
        amount_cell_cents, _, _ = to_cents(ws.cell(r, amount_col).value)
        is_total, why = mg.is_total_row(
            text_cells, row_gross, running_sum,
            name_blank=name_blank, date_blank=date_blank,
            candidates=[(row_gross, running_sum),
                        (amount_cell_cents or 0, running_amount_sum)])
        if is_total:
            report.rows_total_line += 1
            report.rows_rejected += 1
            report.rejected_cents += row_gross
            report.add_issue(mg.Issue(
                "TOTAL_ROW", r,
                f"合计行（{why}），金额 {row_gross / 100:,.2f} 不计入明细",
                row_gross, _row_snapshot(ws, r, max_col, headers)))
            report.total_line_cents += row_gross
            rejected.append({"row_no": r, "amount_cents": row_gross, "kind": "TOTAL_ROW"})
            continue

        # 源表「金额」列有内容但认不出：不能当成空白去按明细原价兜底，
        # 记 0 并挂待查，等人工确认实际实收。
        raw_amount = ws.cell(r, amount_col).value
        amount_blank = raw_amount is None or (
            isinstance(raw_amount, str) and not raw_amount.strip())
        if not amount_blank and amount_cell_cents is None:
            row_issues.append(mg.Issue(
                "AMOUNT_MISSING", r,
                f"金额 {raw_amount!r} 不是可识别的数字，已按 0 记待查",
                0, {"raw_amount": str(raw_amount)}))
            amount_cell_cents = 0

        # 源表业务行金额逐行累计（与采纳/待查/剔除各自累加）：
        # 文末闭合校验拿它跟分项和比对，某行被漏计就会露出残差
        report.source_detail_cents += row_gross

        # ---- 完全重复行：同一个文件里被复制粘贴了两遍 ----
        # 折后金额必须进指纹：同价不同折后是两笔真实业务，不能判成重复
        fingerprint = (record_date.isoformat(), person_name,
                       tuple(sorted((it["code"], it["quantity"], it["unit_price_cents"],
                                     it["refund_cents"], it["final_amount_cents"])
                                    for it in items)))
        if fingerprint in seen_rows:
            report.rows_duplicate += 1
            # 不删：同名同日同金额也可能是两张真实单子，金额照记，挂待查由人确认
            row_issues.append(mg.Issue(
                "DUP_ROW", r,
                f"与第 {seen_rows[fingerprint]} 行完全相同（{person_name} {row_gross / 100:,.2f}），"
                f"可能是重复粘贴，也可能是同套餐多笔",
                row_gross, {}))
        else:
            seen_rows[fingerprint] = r

        running_sum += row_gross
        running_amount_sum += (amount_cell_cents or 0)
        status = "pending" if any(i.severity == mg.REVIEW for i in row_issues) else "ok"
        for issue in row_issues:
            report.add_issue(issue, r, _row_snapshot(ws, r, max_col, headers)
                             if issue.severity != mg.INFO else None)
        parsed_rows.append({
            "row_no": r,
            "record_date": record_date.isoformat(),
            "unit": unit,
            "name": person_name,
            "items": items,
            "check_status": status,
            "row_gross": row_gross,
            # 源表「金额」列：手工台账里收费总额与分项价格常常对不上，
            # 原样存下来，导出时照抄回「金额」列，保证导入导出往返一致。
            "amount_cents": amount_cell_cents,
        })

    # ---- 判重（可选）：该渠道在这个日期区间已有数据，则整表跳过 ----
    if parsed_rows:
        report.date_min = min(row["record_date"] for row in parsed_rows)
        report.date_max = max(row["record_date"] for row in parsed_rows)
    # 逐行判重：跨月连续表（一张表从 9 月记到 10 月）不能按区间整表跳过，
    # 否则新月份的数据会跟着被跳过。按「日期 + 姓名 + 金额」多重集比对，
    # 库内已有几条就抵几条，多出来的才是本月新增。
    if dedupe and parsed_rows:
        lo, hi = report.date_min, report.date_max
        existing_rows = db.list_records(start_date=lo, end_date=hi, channel=channel)
        existing = Counter(
            (old["record_date"], old["name"], int(old["total_cents"]), int(old["real_cents"]))
            for old in existing_rows)
        kept = []
        for row in parsed_rows:
            total = sum(int(it.get("final_amount_cents") or 0) for it in row["items"])
            amount_cents = row.get("amount_cents")
            in_amount = amount_cents is not None
            real_cents = charge_from_lines(amount_cents, [{
                "quantity": int(it.get("quantity") or 0),
                "unit_price_cents": int(it.get("unit_price_cents") or 0),
                "from_package": 1 if in_amount else 0,
            } for it in row["items"]])
            key = (row["record_date"], row["name"], total, real_cents)
            if existing.get(key, 0) > 0:
                existing[key] -= 1
                report.rows_skipped_duplicate += 1
                # 库内已有、本次不处理：不纳入本批次的源表明细口径
                report.source_detail_cents -= total
                continue
            # 同名同日但折后合计或实收不同：可能是改过金额/折后重导，
            # 也可能是同一天第二笔。宁可重复不可漏账：照常入账，挂 DUP_ROW 待查。
            # 姓名不同不做判定——同日同额不同名没有区分度，判了会整批吞人。
            old = next((o for o in existing_rows
                        if o["record_date"] == row["record_date"]
                        and o["name"] == row["name"]
                        and (o["total_cents"] != total or o["real_cents"] != real_cents)),
                       None)
            if old is not None:
                report.add_issue(
                    mg.Issue("DUP_ROW", row["row_no"],
                             f"与库内同日同名记录 #{old['id']}（{old['record_date']} {old['name']}，"
                             f"折后 {old['total_cents'] / 100:,.2f}，实收 {old['real_cents'] / 100:,.2f}）"
                             f"金额不同（本行折后 {total / 100:,.2f}、实收 {real_cents / 100:,.2f}），"
                             f"可能是改过金额或折后重导，也可能是同一天第二笔；已照常入账，"
                             f"请待查确认；若确为同一笔修正，请以本行为准并处理旧记录 #{old['id']}",
                             total, {"existing_record_id": old["id"]}),
                    row["row_no"], _row_snapshot(ws, row["row_no"], max_col, headers))
                row["check_status"] = "pending"
            kept.append(row)
        if report.rows_skipped_duplicate:
            report.warnings.append(
                f"{lo} ~ {hi}：库内已有 {report.rows_skipped_duplicate} 条同日期同姓名同金额的记录，"
                f"已跳过，其余 {len(kept)} 行为新增。")
        parsed_rows = kept
        if not parsed_rows:
            report.status = "SKIPPED"
            report.warnings.append("本次所有行都已存在于库内，无需重复导入。")
            db.add_import_issues(report.batch_id, report.issues)
            db.finish_import_batch(report.batch_id, rows_total=report.rows_total,
                                   rows_rejected=report.rows_rejected,
                                   rejected_cents=report.rejected_cents,
                                   status="SKIPPED")
            # 整表跳过 = 一条新账都没进；本次为表头自动新建的项目不能留下
            _cleanup_created_items(db, created_items)
            return report

    # ---- 单事务批量写库（采纳 + 待查都入库，待查带标记） ----
    code_to_name = {}
    for item in db.get_items():
        code_to_name[item["code"]] = item["name"]
    for name, code in known_by_name.items():
        if code and code not in code_to_name:
            code_to_name[code] = name
    now = datetime.now().isoformat(timespec="seconds")
    row_to_record = {}
    try:
        with db.session() as conn:
            for row in parsed_rows:
                cur = conn.execute(
                    "INSERT INTO records(record_date, channel, unit, name, total_cents, "
                    "charge_cents, "
                    "created_at, updated_at, created_by, updated_by, import_batch_id, check_status) "
                    "VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)",
                    (row["record_date"], channel, row["unit"], row["name"],
                     row.get("amount_cents"), now, now,
                     operator, operator, report.batch_id, row["check_status"]),
                )
                record_id = cur.lastrowid
                row_to_record[row["row_no"]] = record_id
                total = 0
                # Excel 的「金额」列是这一行的实收总额，它已经包含了下面这些明细
                # （模板里本来就不要求分项合计等于金额）。所以这些行要标成"套餐内"，
                # 否则以后在这条账上补录一个项目时，实收会一直停在导进来的金额上，
                # 新项目的钱加不上去——导出跟软件对不上，财务就错账。
                in_amount = 1 if row.get("amount_cents") is not None else 0
                for line in row["items"]:
                    final = int(line.get("final_amount_cents") or 0)
                    total += final
                    conn.execute(
                        "INSERT INTO record_items(record_id, item_code, item_name, quantity, "
                        "unit_price_cents, refund_cents, final_amount_cents, created_by, "
                        "from_package) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (record_id, line["code"], code_to_name.get(line["code"], line["code"]),
                         line["quantity"], line["unit_price_cents"], line["refund_cents"], final,
                         operator, in_amount),
                    )
                conn.execute("UPDATE records SET total_cents=? WHERE id=?", (total, record_id))
                report.rows_imported += 1
                report.excel_final_sum_cents += total
                if row["check_status"] == "pending":
                    report.rows_pending += 1
                    report.pending_cents += total
                else:
                    report.rows_accepted += 1
                    report.accepted_cents += total
    except Exception as exc:  # 事务失败整体回滚
        report.warnings.append(f"批量写入失败，本表全部回滚：{exc}")
        report.rows_imported = 0
        report.excel_final_sum_cents = 0
        report.rows_accepted = report.rows_pending = 0
        report.accepted_cents = report.pending_cents = 0
        report.status = "FAILED"
        # 写库已回滚：本次自动新建的项目、批次与问题单一并撤回，不留孤儿
        # （否则孤立项目会让后续每条导出都多出空列）
        _cleanup_created_items(db, created_items)
        with db.session() as conn:
            conn.execute("DELETE FROM import_issues WHERE batch_id=?", (report.batch_id,))
            conn.execute("DELETE FROM import_batches WHERE id=?", (report.batch_id,))
        return report

    # 把"行号 → 记录 id"补到问题单上：关掉这条问题就代表这笔钱已经核过了
    for issue in report.issues:
        if not issue.get("record_id"):
            issue["record_id"] = row_to_record.get(issue["row_no"])
    db.add_import_issues(report.batch_id, report.issues)

    # ---- 内部恒等式自校验：源表明细 = 采纳 + 待查 + 剔除 ----
    # source_detail_cents 在解析时逐行独立累计，不再由各分项反推——
    # 否则两侧恒等，残差永远是 0，漏行也看不出来。
    rejected_business = sum(r["amount_cents"] for r in rejected if r["kind"] != "TOTAL_ROW")
    report.closure_diff_cents = (report.source_detail_cents
                                 - (report.accepted_cents + report.pending_cents
                                    + rejected_business))
    # 没有外部控制总额时，先用源表合计行作为参照（内部来源，只能验完整性）
    report.control_cents = report.total_line_cents or report.excel_final_sum_cents
    report.diff_cents = report.control_cents - report.excel_final_sum_cents
    if report.issue_count(mg.REVIEW) or (not report.rows_imported and report.rows_rejected):
        report.status = "NEEDS_REVIEW"
    else:
        report.status = "PASS"
    db.finish_import_batch(
        report.batch_id,
        rows_total=report.rows_total,
        rows_accepted=report.rows_accepted,
        rows_pending=report.rows_pending,
        rows_rejected=report.rows_rejected,
        accepted_cents=report.accepted_cents,
        pending_cents=report.pending_cents,
        rejected_cents=report.rejected_cents,
        control_cents=report.control_cents,
        diff_cents=report.diff_cents,
        status=report.status,
    )
    # 正常/全拒两条路都要清掉本次自动新建、但没有任何明细引用的项目
    _cleanup_created_items(db, created_items)
    return report


def import_workbook(db, path, year=None, operator="导入", dedupe=False):
    """导入整个工作簿，返回 (report 列表, 未知工作表名列表)。

    工作表按名称匹配台账类型；名称对不上的工作表跳过并记录。
    dedupe=True 时，某渠道在目标库对应日期区间已有数据则整表跳过（用于多月追加）。
    """
    if year is None:
        year = date.today().year
    wb = openpyxl.load_workbook(path, data_only=True, read_only=False)
    # 匹配时也归一化：模板导出的表名偶尔带尾随空格，按原样比会整张表被判"未知"丢掉
    channel_names = {normalize_channel(ch["name"]) for ch in db.get_channels()}
    reports, skipped_sheets = [], []
    for ws in wb.worksheets:
        if normalize_channel(ws.title) not in channel_names:
            skipped_sheets.append(ws.title)
            continue
        reports.append(import_sheet(db, ws, year, operator=operator, dedupe=dedupe,
                                    source_file=str(path)))
    wb.close()
    return reports, skipped_sheets
