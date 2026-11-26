# -*- coding: utf-8 -*-
"""账目自检：验证「单项准确 / 返款准确 / 月度汇总对得上」三条验收标准。

**两条独立的线，各查各的**
--------------------------
- **折后（返款）线**：返给检查科室的钱。1~3 层下面这些校验都属于它。
- **实收线**：体检中心实实在在收到的钱，是跟医院财务对账的主口径。
  单独一组比对（`charge_totals()`），从库里的原始行重算一遍，
  再和查询页 / 统计页 / 按月三处对齐。

为什么必须分开：折后对得上，不代表实收对得上。套餐打包价被清掉、
套餐外项目漏收、整单实收被重复加，这些错都不会让折后变一分钱。

三层校验，逐层收口
------------------
1. 明细合法  明细行 final_amount_cents 非负、为整数分（v1.12 起折后人工填写，不再派生）
2. 单项准确  记录 total_cents == Σ 该记录明细的 final_amount_cents
3. 汇总对得上 Σ records.total == Σ 明细 final == 统计页汇总 == Σ 按项目 == Σ 按月

三条都用「分」做整数比较，**不设容差**：软件自己算的账必须精确相等，
差 1 分就是真差异。旧 Excel 导入批次可能带分位漂移，那是源数据问题，
应当在导入环节记 issue，不能靠放宽这里来"对平"。

筛选条件复用 Database._range_conditions，和统计页共用同一把尺子——
否则"对得上"可能只是因为两边漏了同样的行。

只读：本模块不写库。
"""
from dataclasses import dataclass, field

from .database import line_charge_cents, resolve_charge_cents

FAIL = "FAIL"
WARN = "WARN"

# 折后（返款）线 —— 返给检查科室的钱
TOTAL_LABELS = (
    ("book_cents", "账面合计（记录合计之和）"),
    ("detail_cents", "明细合计（Σ 返款合计）"),
    ("stats_cents", "统计页汇总"),
    ("item_sum_cents", "Σ 按项目汇总"),
    ("month_sum_cents", "Σ 按月汇总"),
)

# 实收线 —— 中心实际收到的钱，跟财务对账的主口径
CHARGE_LABELS = (
    ("book_charge_cents", "账面实收（库里逐单重算）"),
    ("page_charge_cents", "查询页实收"),
    ("stats_charge_cents", "统计页实收"),
    ("month_charge_cents", "Σ 按月实收"),
)


@dataclass
class Finding:
    code: str
    level: str
    message: str
    record_id: int = 0
    item_id: int = 0
    record_date: str = ""
    channel: str = ""
    diff_cents: int = 0


@dataclass
class BookCheck:
    start: str = ""
    end: str = ""
    channel: str = ""
    record_count: int = 0
    item_count: int = 0
    book_cents: int = 0
    detail_cents: int = 0
    price_cents: int = 0
    stats_cents: int = 0
    item_sum_cents: int = 0
    month_sum_cents: int = 0
    pending_cents: int = 0
    pending_count: int = 0
    # 实收线（与上面折后线互相独立）
    book_charge_cents: int = 0
    page_charge_cents: int = 0
    stats_charge_cents: int = 0
    month_charge_cents: int = 0
    findings: list = field(default_factory=list)

    @property
    def ok(self):
        """金额口径一致 **且** 没有待查记录，才算真正通过。

        只看 FAIL 会得出"完全对得上"的错误结论：pending 的钱已经计入汇总，
        但它是可疑的、人还没核过。金额对得上 ≠ 账可信。
        """
        return not any(f.level == FAIL for f in self.findings) and self.pending_count == 0

    @property
    def fail_count(self):
        return sum(1 for f in self.findings if f.level == FAIL)

    @property
    def warn_count(self):
        return sum(1 for f in self.findings if f.level == WARN)

    def totals(self):
        """折后（返款）口径，给 CLI / 界面统一出数：(说明, 分)。"""
        return [(label, getattr(self, key)) for key, label in TOTAL_LABELS]

    def charge_totals(self):
        """实收口径，单独一组出数 —— 不要和折后混在一张表里看。"""
        return [(label, getattr(self, key)) for key, label in CHARGE_LABELS]


def _where(clause, extra=""):
    if not clause:
        return f"WHERE {extra}" if extra else ""
    return f"{clause} AND {extra}" if extra else clause


def check_books(db, start="", end="", channel=""):
    """按区间做一次全量自检，返回 BookCheck。

    【已不再被界面调用】v1.13 起「账目自检」改成按记账人对账（AuditByOperatorDialog），
    只统计实收，不再弹这一串口径结论。本函数只被历史测试引用。

    注意它的五条口径全部基于 final_amount_cents（折后），**完全不校验实收**——
    想用"自检通过"证明金额没问题是不成立的。需要核对实收请用
    `Database.list_records()['real_cents']` 或 `stats_charge_overview()`。
    """
    result = BookCheck(start=start, end=end, channel=channel)
    clause, params = db._range_conditions(start, end, channel)

    with db.session() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(r.total_cents), 0) AS cents, "
            "COALESCE(SUM(CASE WHEN r.check_status='pending' THEN r.total_cents ELSE 0 END), 0) "
            f"AS pending, COALESCE(SUM(CASE WHEN r.check_status='pending' THEN 1 ELSE 0 END), 0) "
            f"AS pending_n FROM records r {clause}", params).fetchone()
        result.record_count, result.book_cents = row[0], row[1]
        result.pending_cents, result.pending_count = row[2], row[3]

        row = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(ri.final_amount_cents), 0) AS cents, "
            "COALESCE(SUM(ri.unit_price_cents * ri.quantity), 0) AS price "
            f"FROM record_items ri JOIN records r ON r.id = ri.record_id {clause}",
            params).fetchone()
        result.item_count, result.detail_cents, result.price_cents = row[0], row[1], row[2]

        # 第 2 层：记录合计 vs 该记录明细之和
        for row in conn.execute(
            "SELECT r.id, r.record_date, r.channel, r.name, r.total_cents, "
            "COALESCE(SUM(ri.final_amount_cents), 0) AS detail_cents, COUNT(ri.id) AS line_count "
            "FROM records r LEFT JOIN record_items ri ON ri.record_id = r.id "
            f"{clause} GROUP BY r.id "
            "HAVING r.total_cents <> COALESCE(SUM(ri.final_amount_cents), 0)", params):
            diff = row["total_cents"] - row["detail_cents"]
            if row["line_count"] == 0:
                code, level = "EMPTY_RECORD", FAIL if row["total_cents"] else WARN
                message = (f"记录 #{row['id']}（{row['record_date']} {row['channel']} "
                           f"{row['name']}）没有任何明细，却记着 {row['total_cents'] / 100:,.2f} 元")
            else:
                code, level = "RECORD_TOTAL", FAIL
                message = (f"记录 #{row['id']}（{row['record_date']} {row['channel']} "
                           f"{row['name']}）记录合计 {row['total_cents'] / 100:,.2f} 元，"
                           f"明细之和 {row['detail_cents'] / 100:,.2f} 元，差 {diff / 100:+,.2f}")
            result.findings.append(Finding(code, level, message, record_id=row["id"],
                                           record_date=row["record_date"],
                                           channel=row["channel"], diff_cents=diff))

        # 第 1 层：明细折后金额本身是否成立。
        # v1.12 起「折后」由人工填写——它是给检查科室的诊断费/返款，按每个人的
        # 折扣比例而定，软件不推导它，所以这里不再校验「= 每份返款 × 数量」，
        # 只保证金额本身合法（不能为负）。
        for row in conn.execute(
            "SELECT ri.id, ri.record_id, ri.item_name, ri.final_amount_cents, "
            "r.record_date, r.channel "
            "FROM record_items ri JOIN records r ON r.id = ri.record_id "
            f"{_where(clause, 'ri.final_amount_cents < 0')}",
            params):
            result.findings.append(Finding(
                "ITEM_FINAL", FAIL,
                f"明细 #{row['id']}（{row['record_date']} {row['channel']} {row['item_name']}）"
                f"折后金额为负 {row['final_amount_cents'] / 100:,.2f}",
                record_id=row["record_id"], item_id=row["id"],
                record_date=row["record_date"], channel=row["channel"],
                diff_cents=row["final_amount_cents"]))

        # 孤儿明细：记录已删但明细残留（外键未生效的历史库），会让明细虚多。
        # 孤儿行不带 record_date，没法按区间过滤——只有"全库"口径下这条检查才成立，
        # 否则会出现"筛 10 月却报 8 月的孤儿行"，与开头"复用同一把尺子"的承诺不符。
        if not (start or end or channel):
            row = conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(final_amount_cents), 0) AS cents "
                "FROM record_items ri WHERE NOT EXISTS "
                "(SELECT 1 FROM records r WHERE r.id = ri.record_id)").fetchone()
            if row["n"]:
                result.findings.append(Finding(
                    "ORPHAN_ITEM", WARN,
                    f"有 {row['n']} 行明细找不到所属记录（合计 {row['cents'] / 100:,.2f} 元），"
                    "不进任何汇总，但会让明细表变脏", diff_cents=row["cents"]))

    # 第 3 层：统计页的三条汇总路径必须与账面一致
    totals = db.stats_totals(start, end, channel)
    result.stats_cents = totals["total_refund_cents"]
    result.item_sum_cents = sum(x["total_refund_cents"] for x in db.stats_by_item(start, end, channel))
    result.month_sum_cents = sum(x["total_refund_cents"] for x in db.stats_by_month(start, end, channel))

    for key, code, name in (("stats_cents", "STATS_MISMATCH", "统计页总汇总"),
                            ("item_sum_cents", "ITEM_SUM_MISMATCH", "按项目汇总之和"),
                            ("month_sum_cents", "MONTH_SUM_MISMATCH", "按月汇总之和")):
        diff = getattr(result, key) - result.book_cents
        if diff:
            result.findings.append(Finding(
                code, FAIL,
                f"{name} {getattr(result, key) / 100:,.2f} 元与账面合计 "
                f"{result.book_cents / 100:,.2f} 元差 {diff / 100:+,.2f} 元",
                diff_cents=diff))

    if totals["record_count"] != result.record_count:
        result.findings.append(Finding(
            "COUNT_MISMATCH", WARN,
            f"统计页笔数 {totals['record_count']} 与账面 {result.record_count} 不一致"
            "（通常是某条记录没有任何明细，金额为 0 不影响总额）",
            diff_cents=0))

    # ---- 实收线：与上面的折后线完全独立 ----
    # 从库里的原始行重算一遍（不经 list_records 的 SQL），这样如果哪条 SQL 悄悄
    # 漏了套餐价 / 多加了套餐外行，两个数就会分叉——自己跟自己比没有意义。
    with db.session() as conn:
        rec_rows = conn.execute(
            f"SELECT r.id, r.charge_cents FROM records r {clause}", params).fetchall()
        line_rows = conn.execute(
            "SELECT ri.record_id, ri.quantity, ri.unit_price_cents, ri.charge_cents, "
            "ri.from_package FROM record_items ri JOIN records r ON r.id = ri.record_id "
            f"{clause}", params).fetchall()
    by_record = {}
    for line_row in line_rows:
        by_record.setdefault(line_row["record_id"], []).append(dict(line_row))
    book_charge = 0
    for rec_row in rec_rows:
        group = by_record.get(rec_row["id"], [])
        book_charge += resolve_charge_cents(
            rec_row["charge_cents"],
            sum(line_charge_cents(x) for x in group),
            sum(line_charge_cents(x) for x in group if not x["from_package"]),
            any(x["from_package"] for x in group))
    result.book_charge_cents = book_charge
    result.page_charge_cents = sum(
        record["real_cents"] for record in db.list_records(
            start_date=start, end_date=end, channel=channel))
    overview = db.stats_charge_overview(start, end, channel)
    result.stats_charge_cents = overview["totals"]["charge_cents"]
    result.month_charge_cents = sum(m["charge_cents"] for m in overview["months"])

    for key, code, name in (
            ("page_charge_cents", "CHARGE_PAGE_MISMATCH", "查询页实收"),
            ("stats_charge_cents", "CHARGE_STATS_MISMATCH", "统计页实收"),
            ("month_charge_cents", "CHARGE_MONTH_MISMATCH", "按月实收之和")):
        diff = getattr(result, key) - result.book_charge_cents
        if diff:
            result.findings.append(Finding(
                code, FAIL,
                f"【实收】{name} {getattr(result, key) / 100:,.2f} 元与账面实收 "
                f"{result.book_charge_cents / 100:,.2f} 元差 {diff / 100:+,.2f} 元"
                "（实收是跟财务对账的主口径，先查这里）",
                diff_cents=diff))

    if result.pending_count:
        result.findings.append(Finding(
            "PENDING_RECORDS", WARN,
            f"另有 {result.pending_count} 笔金额可疑的记录（合计 "
            f"{result.pending_cents / 100:,.2f} 元）已经入账、但还没核对；"
            "金额口径能对上，不代表这些钱可信，核完才算真正通过",
            diff_cents=result.pending_cents))

    return result
