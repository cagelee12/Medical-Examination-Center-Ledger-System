# -*- coding: utf-8 -*-
"""从真实台账里统计「体检项目默认单价 / 每份返款」，作为价格表的默认值。

为什么单独成模块
----------------
价格不该拍脑袋填，而是从历史台账里跑出来的行情。统计口径固定在本文件里，
工具（tools/import_prices.py）与测试共用同一份实现，避免两处规则漂移。

三条硬口径
----------
1. **单价 <= 0 的样本不参与统计**。台账里填 0 表示"这次没收钱/没做"，
   不是行情；把 0 算进去会让"最常见的价"变成 0。
2. **单价与返款必须成对取众数**。分别取众数会拼出"收 486 返 35.1"这种
   台账里根本不存在的组合，录账时按它算出来的钱是错的。
3. **只有数量的列不给默认单价**。台账「普检」列填的是人数（3 人、7 人），
   当成单价就会让每笔账凭空多算钱——这正是旧库里「普检 3 元」的来历。

除此外还有一条弱提示：样本数低于阈值时照给建议值，但标 `low_samples`，
由调用方在报告里写"样本少，请人工复核"。
"""
from __future__ import annotations

import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import openpyxl

from .importer import LABEL_ALIAS, _clean_label, _sheet_layout, to_cents

# 只有数量的列：台账里填的是份数/人数，绝不参与金额定价
QUANTITY_ONLY_CODES = frozenset({"general"})
DEFAULT_MIN_SAMPLES = 10


def normalize_label(text):
    """标签归一化：全角转半角、去掉所有空白、英文转小写。

    真实台账里同一个项目会写成"无痛肠镜+胃镜"和"无痛肠镜＋胃镜"（全角加号）、
    "CT 4楼"和"CT4楼"，不归一化就会当成两个项目各算一半样本。
    """
    if text is None:
        return ""
    return "".join(unicodedata.normalize("NFKC", str(text)).split()).lower()


def _alias_index():
    """归一化后的 标签 -> 项目代码 索引。"""
    index = {}
    for label, code in LABEL_ALIAS.items():
        index[normalize_label(label)] = code
    return index


@dataclass
class Suggestion:
    """某个项目的建议默认价。"""

    code: str
    price_cents: int
    refund_cents: int
    samples: int                      # 有效样本（单价 > 0 的行数）
    hit: int                          # 众数命中次数
    total_rows: int                   # 该列出现过的总行数（含 0 价）
    alternatives: tuple = ()          # ((price, refund, count), ...) 前几名
    low_samples: bool = False
    quantity_only: bool = False
    note: str = ""

    @property
    def share(self):
        return self.hit * 100.0 / self.samples if self.samples else 0.0

    @property
    def discount_percent(self):
        if not self.price_cents:
            return 0.0
        return self.refund_cents * 100.0 / self.price_cents


@dataclass
class ScanResult:
    """一次扫描的结果。"""

    source: str = ""
    sheets: list = field(default_factory=list)
    counters: dict = field(default_factory=dict)        # code -> Counter[(price, refund)]
    labels: dict = field(default_factory=dict)          # code -> {原始标签}
    total_rows: dict = field(default_factory=dict)      # code -> 列出现过的总行数
    quantity_only: set = field(default_factory=set)     # code -> 该列只有数量
    unmatched: dict = field(default_factory=dict)       # 未知标签 -> Counter

    def suggest(self, code, min_samples=DEFAULT_MIN_SAMPLES):
        """按口径算出建议价；没有任何有效样本时返回 None（调用方保留现值）。"""
        counter = self.counters.get(code)
        if not counter:
            return None
        suggestions = suggest_all({code: counter}, min_samples=min_samples,
                                  quantity_only=self.quantity_only,
                                  total_rows=self.total_rows)
        return suggestions.get(code)


def suggest_all(counters, min_samples=DEFAULT_MIN_SAMPLES, quantity_only=(), total_rows=None):
    """把 {code: Counter[(price, refund)]} 转成 {code: Suggestion}。

    Args:
        counters: 每个项目到「(单价, 返款) 组合 -> 出现次数」的映射。
        min_samples: 低于该样本数时标记 low_samples（仍然给建议值）。
        quantity_only: 只有数量的项目代码集合，这些项目一律给 0/0。
        total_rows: 每个项目该列出现过的总行数（含 0 价），用于报告。
    """
    quantity_only = set(quantity_only)
    total_rows = total_rows or {}
    result = {}
    for code, counter in counters.items():
        if code in quantity_only or code in QUANTITY_ONLY_CODES:
            result[code] = Suggestion(
                code=code, price_cents=0, refund_cents=0,
                samples=0, hit=0, total_rows=total_rows.get(code, 0),
                quantity_only=True,
                note="台账里这一列填的是份数/人数，不是金额，不设默认单价",
            )
            continue
        # 口径 1：单价为 0 / 空的样本不算行情
        valid = Counter({pair: n for pair, n in counter.items() if pair[0] and pair[0] > 0})
        if not valid:
            continue
        # 口径 2：单价与返款成对取众数
        (price, refund), hit = valid.most_common(1)[0]
        refund = refund or 0
        alternatives = tuple((p, r or 0, n) for (p, r), n in valid.most_common(3))
        samples = sum(valid.values())
        result[code] = Suggestion(
            code=code, price_cents=price, refund_cents=refund,
            samples=samples, hit=hit, total_rows=total_rows.get(code, samples),
            alternatives=alternatives, low_samples=samples < min_samples,
        )
    return result


def scan_workbook(path, known_names=None):
    """扫描一个台账工作簿，返回各项目的价格样本分布。

    Args:
        path: 台账 .xlsx 路径。
        known_names: 可选，{软件里的项目名称: 项目代码}。别名表认不出的标签会再按
            名称匹配一次——真实台账里"无痛肠镜+胃镜"写成全角加号，别名表没有这条，
            不按名称兜底就会被当成"库里没有的项目"。
    """
    path = Path(path)
    wb = openpyxl.load_workbook(path, data_only=True)
    result = ScanResult(source=str(path), sheets=list(wb.sheetnames))
    alias = _alias_index()
    known = {normalize_label(name): code for name, code in (known_names or {}).items()}

    for ws in wb.worksheets:
        max_col, max_row = ws.max_column, ws.max_row
        headers = [_clean_label(ws.cell(1, c).value) for c in range(1, max_col + 1)]
        _name_col, _amount_col, first_item_col, _has_unit = _sheet_layout(ws)
        columns = _item_columns(headers, first_item_col, max_col)

        for price_col, final_col, label, final_label in columns:
            code = _resolve_code(label, alias, known)
            counter = result.counters.setdefault(code, Counter())
            result.labels.setdefault(code, set()).add(label)
            if final_col is None:
                result.quantity_only.add(code)
            for row_no in range(2, max_row + 1):
                price_value = ws.cell(row_no, price_col).value
                final_value = ws.cell(row_no, final_col).value if final_col else None
                if _is_blank(price_value) and _is_blank(final_value):
                    continue
                result.total_rows[code] = result.total_rows.get(code, 0) + 1
                price_cents = to_cents(price_value)[0]
                refund_cents = to_cents(final_value)[0] if final_col else None
                # 血库/病理的"折扣"列既可能是金额，也可能写成 0.7 这样的比例
                if final_label == "折扣" and price_cents and not _is_blank(final_value):
                    ratio = _to_decimal(final_value)
                    if ratio is not None and 0 < ratio <= 1:
                        refund_cents = int((Decimal(price_cents) * ratio).quantize(Decimal("1")))
                counter[(price_cents, refund_cents)] += 1
    return result


def _item_columns(headers, first_item_col, max_col):
    """识别「项目列 + 紧随其后的折后/折扣列」，与导入器保持同一套规则。"""
    columns = []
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
            columns.append((c, c + 1, label, next_label))
            c += 2
            continue
        columns.append((c, None, label, None))
        c += 1
    return columns


def _resolve_code(label, alias, known=None):
    """标签 -> 项目代码；认不出的返回 "label:原名"，只用于报告，不改库。"""
    known = known or {}
    key = normalize_label(label)
    code = alias.get(key)
    if code is None and key.endswith("原价"):
        code = alias.get(key[:-2])
    if code is not None and code.startswith("custom:"):
        # 别名表标了"导入时自动新建"，库里也许真有同名项目，按名称再确认一次
        code = known.get(normalize_label(code.split(":", 1)[1]))
    if code is None:
        code = known.get(key)
    if code is None and key.endswith("原价"):
        code = known.get(key[:-2])
    if code is None:
        return f"label:{label}"
    return code


def _is_blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _to_decimal(value):
    try:
        if isinstance(value, bool) or value is None:
            return None
        return Decimal(str(value).strip())
    except Exception:
        return None
