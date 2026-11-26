# -*- coding: utf-8 -*-
"""金额类数据的处理规则：判定、校验、自动计算、差额核对。

判定原则
--------
一个字段是否属于「金额类」，不看列名里有没有"金额"两个字，
而看它**是否进入金额计算链路**：

    数量 × 收费单价        = 应收（收费口径）
    每份返款 × 数量        = 返款合计（折后）
    Σ 返款合计             = 记录合计
    Σ 记录合计             = 报表 / 月度汇总

进入这条链路的字段一律 MONEY：必须完整解析、必须校验、必须自动计算，
解析失败也不允许"跳过"，只能标记为待查（REVIEW）后仍然入账。
不进入链路的字段是 DIMENSION：允许为空，按跳过处理并记录原因，后续可补录。
期间与渠道是 KEY：决定这笔钱算到哪个月、哪个渠道，错了会静默改变汇总，
因此既不能跳过、也不能默认为空，必须显式判定。

三级处置
--------
BLOCK  ：不是业务行（合计行、完全重复行、无日期），不入库，金额计入 rejected。
REVIEW ：是业务行但金额可疑（负数、折后>原价、金额缺失、无项目有金额），
         入库并标记 check_status='pending'，金额计入 pending，必须人工复核。
INFO   ：可自动解释的偏差（有金额无单价、分位舍入），入库，check_status='ok'。
"""
from dataclasses import dataclass, field
from decimal import Decimal

BLOCK = "BLOCK"
REVIEW = "REVIEW"
INFO = "INFO"

PASS = "PASS"
WARN = "WARN"
FAIL = "FAIL"

# ---- 字段分类表（对外公开，导入报告、界面提示、导出说明共用同一份口径）----
FIELD_CLASS = {
    # 金额类：参与任何金额运算，不得跳过
    "quantity": ("MONEY", "数量", "与单价相乘得应收"),
    "unit_price_cents": ("MONEY", "收费单价", "应收口径"),
    # v1.12 起「每份返款」不再参与任何计算：折后金额由人直接填。
    "refund_cents": ("DIMENSION", "每份返款（已废弃）", "v1.12 起由折后金额取代，不再计算"),
    "final_amount_cents": ("MONEY", "折后金额", "人工填写的诊断费/返款，直接进记录合计"),
    "total_cents": ("MONEY", "记录合计", "参与报表汇总"),
    # 非金额类：不参与金额运算，允许跳过并标记
    "name": ("DIMENSION", "姓名", "归因维度，留空可补录"),
    "unit": ("DIMENSION", "单位", "归因维度，留空可补录"),
    "gender": ("DIMENSION", "性别", "归因维度，留空可补录"),
    "remark": ("DIMENSION", "备注", "说明性文本"),
    # 期间/渠道：决定金额归属，既不能跳过也不能默认为空
    "record_date": ("KEY", "日期", "决定计入哪个月，错则静默改汇总"),
    "channel": ("KEY", "渠道", "决定计入哪个台账"),
    "item_code": ("KEY", "项目", "价格查找键，缺失时金额挂未分类"),
    "created_by": ("KEY", "录入人", "来源追溯"),
}

MONEY_FIELDS = tuple(k for k, v in FIELD_CLASS.items() if v[0] == "MONEY")
DIMENSION_FIELDS = tuple(k for k, v in FIELD_CLASS.items() if v[0] == "DIMENSION")
KEY_FIELDS = tuple(k for k, v in FIELD_CLASS.items() if v[0] == "KEY")


@dataclass(frozen=True)
class Rule:
    code: str
    severity: str
    title: str
    detail: str
    recovery: str


RULES = {
    "TOTAL_ROW": Rule("TOTAL_ROW", BLOCK, "合计/小计行",
                      "该行是表内汇总，不是一笔业务，重复计入会让月度合计虚增。",
                      "确认后从源表删除；若确为业务行，请在源表加注后重导。"),
    "DUP_ROW": Rule("DUP_ROW", REVIEW, "疑似重复行",
                    "日期、姓名与全部金额与前面某行完全一致。可能是复制粘贴重复，"
                    "也可能是同名套餐当天办了多笔（台账里常把套餐名填在姓名列）。",
                    "确认是重复就删掉多出来的那条；确认是两笔业务就关闭本条问题。"),
    "NO_DATE": Rule("NO_DATE", BLOCK, "无可用日期",
                    "缺日期且无法沿用上一行，无法确定计入哪个月。",
                    "在源表补日期后，按行号定向重导。"),
    "NO_NAME": Rule("NO_NAME", BLOCK, "无可用姓名",
                    "姓名为空且无上一行可沿用，无法归到人。",
                    "在源表补姓名后，按行号定向重导。"),
    "EMPTY_ROW": Rule("EMPTY_ROW", BLOCK, "无任何金额",
                      "整行没有项目也没有金额，不是一笔记账业务。",
                      "如确有业务，请在源表补金额后重导。"),
    "NEG_AMOUNT": Rule("NEG_AMOUNT", REVIEW, "金额为负数",
                       "可能是退款冲销，也可能是录入错误；两种情况对汇总的影响相反。",
                       "确认是冲销就保留，是笔误就改源表后重导；未确认前挂待查。"),
    "FINAL_GT_PRICE": Rule("FINAL_GT_PRICE", INFO, "折后大于原价",
                           "折后是给科室的诊断费，通常小于原价。大于原价多见于两列填反，"
                           "但也可能是特殊约定；软件只留痕，不挂待查。",
                           "核对这一行的原价与折后两列是否填反。"),
    # 【已废弃】v1.12 取消「每份返款」字段，本规则无数据来源。
    "REFUND_GT_PRICE": Rule("REFUND_GT_PRICE", REVIEW, "返款大于收费（已废弃）",
                            "【已废弃】v1.12 起没有「每份返款」，本规则不参与计算。",
                            "无需处理。"),
    "AMOUNT_MISSING": Rule("AMOUNT_MISSING", REVIEW, "金额缺失",
                           "该项目有名称但金额列为空，缺少金额就无法计入汇总。",
                           "补金额后重导；不要用邻行或上月单价推算。"),
    "ITEM_MISSING": Rule("ITEM_MISSING", REVIEW, "有金额无项目",
                         "该行有金额但认不出对应项目，金额已保留并挂到「未分类」。",
                         "在价格表确认项目归属后，把该行改挂到正确项目。"),
    "NON_NUMERIC": Rule("NON_NUMERIC", REVIEW, "金额不是数字",
                        "单元格内容无法解析为金额（如 '33. 9'、'待定'）。",
                        "修正为纯数字后重导。"),
    "PRICE_MISSING": Rule("PRICE_MISSING", INFO, "有金额无单价",
                          "只记了返款金额没记收费单价，返款仍可入账，收费口径不完整。",
                          "如需收费口径，补录单价。"),
    # 【已废弃】v1.12 起「折后」改为人工直接填写，不再派生自「每份返款 × 数量」，
    # 这条规则与 check_final_consistency 都不参与任何计算，只保留测试引用。
    # 不要接回 validate_line / 导入链路：会把"每人折扣不同"的正当数据判成错误。
    "FINAL_MISMATCH": Rule("FINAL_MISMATCH", REVIEW, "返款合计与单价不符（已废弃）",
                           "【已废弃】v1.12 起折后为人工填写，不再由每份返款推导。",
                           "无需处理。这条规则不参与计算。"),
    "SUBCENT": Rule("SUBCENT", INFO, "分位以下零头",
                    "金额多于两位小数，已按四舍五入到分，漂移单独累计。",
                    "无需处理，漂移在批次报告中列明。"),
    "QUANTITY_INVALID": Rule("QUANTITY_INVALID", BLOCK, "数量不成立",
                             "数量是金额链路的乘数，必须大于 0；0 或负数会让这行金额失去意义。",
                             "改为正确数量；确属冲销时请调整每份返款，不要把数量写成负数。"),
}


@dataclass
class Issue:
    code: str
    row_no: int = 0
    message: str = ""
    amount_cents: int = 0
    raw: dict = field(default_factory=dict)

    @property
    def severity(self):
        return RULES[self.code].severity

    @property
    def title(self):
        return RULES[self.code].title

    @property
    def recovery(self):
        return RULES[self.code].recovery


TOTAL_KEYWORDS = ("合计", "总计", "小计", "共计", "总额", "合 计", "total", "sum")


def looks_like_total_text(value):
    """单元格文本是否像"合计/小计"这类汇总行标记。"""
    if value is None:
        return False
    text = str(value).strip().lower().replace(" ", "")
    if not text:
        return False
    return any(k in text for k in TOTAL_KEYWORDS)


def is_total_row(text_cells, amount_cents, running_sum_cents,
                 name_blank=False, date_blank=False, candidates=None):
    """判定合计行。

    两条独立证据：
    1. 任一文本单元格含"合计/小计/总计"；
    2. 三件结构特征同时成立：姓名列空 + 日期列空 + 金额落在"此前各行之和"附近
       ——用来抓那些没写"合计"两个字的汇总行。

    第 2 条的容差不能只用 1 分：Excel 里合计行是浮点累加，与逐行四舍五入后再相加
    常常差几分钱（实测一份 1711 行的表差 8 分）。所以取「100 分」与「千分之一」
    的较大者；同时要求姓名与日期都为空，避免误伤"连续两笔同价业务"。
    """
    for cell in text_cells:
        if looks_like_total_text(cell):
            return True, "文本含合计/小计"
    if not (name_blank and date_blank and amount_cents and amount_cents > 0):
        return False, ""
    for row_total, running_total in (candidates or [(amount_cents, running_sum_cents)]):
        if not row_total or running_total <= 0:
            continue
        tolerance = max(100, int(abs(running_total) * 0.001))
        if abs(row_total - running_total) <= tolerance:
            return True, "姓名与日期皆空，金额等于此前各行之和"
    return False, ""


def check_amount(price_cents, final_cents, raw_price, raw_final, row_no=0, label=""):
    """校验一对（收费单价, 返款合计），返回 Issue 列表。

    这两个数都在金额链路上，任何一个不可信都必须显式标记，不能 silently 丢。
    """
    issues = []
    tag = f"{label}：" if label else ""
    if raw_price not in (None, "") and price_cents is None:
        issues.append(Issue("NON_NUMERIC", row_no, f"{tag}单价 {raw_price!r} 不是数字",
                            0, {"raw_price": str(raw_price)}))
    if raw_final not in (None, "") and final_cents is None:
        issues.append(Issue("NON_NUMERIC", row_no, f"{tag}金额 {raw_final!r} 不是数字",
                            0, {"raw_final": str(raw_final)}))
    if final_cents is None and price_cents is None:
        if raw_price not in (None, "") or raw_final not in (None, ""):
            issues.append(Issue("AMOUNT_MISSING", row_no, f"{tag}金额与单价都无法解析", 0, {}))
        return issues
    if final_cents is None and price_cents is not None and price_cents > 0:
        issues.append(Issue("AMOUNT_MISSING", row_no,
                            f"{tag}有单价 {price_cents / 100:.2f} 但缺返款金额",
                            price_cents, {}))
    if final_cents is not None and final_cents < 0:
        issues.append(Issue("NEG_AMOUNT", row_no, f"{tag}金额为负 {final_cents / 100:.2f}",
                            final_cents, {}))
    if price_cents is not None and price_cents < 0:
        issues.append(Issue("NEG_AMOUNT", row_no, f"{tag}单价为负 {price_cents / 100:.2f}",
                            price_cents, {}))
    if (final_cents is not None and price_cents is not None
            and price_cents > 0 and final_cents > price_cents):
        # v1.12 起折后是给科室的诊断费，按每个人的折扣比例而定。折后大于原价
        # 多半是把两列填反了，但软件不替人下结论——只记一条 INFO，不挂待查。
        issues.append(Issue("FINAL_GT_PRICE", row_no,
                            f"{tag}折后 {final_cents / 100:.2f} 大于原价 {price_cents / 100:.2f}",
                            final_cents - price_cents, {}))
    if final_cents is not None and final_cents > 0 and not price_cents:
        issues.append(Issue("PRICE_MISSING", row_no, f"{tag}有折后金额无单价", final_cents, {}))
    return issues


def check_final_consistency(quantity, refund_cents, final_cents, row_no=0, label=""):
    """【已废弃，v1.12 起不参与任何计算】返款合计 vs 每份返款 × 数量。

    折后金额现在是人工按每个人的折扣比例填写的，软件算不出来，也不能拿它
    反推单价。**不要把这个函数接回 validate_line / 保存 / 导入链路**——
    它会把"同一项目两个人折扣不同"的正当数据判成 FINAL_MISMATCH。
    保留仅为兼容历史测试；新代码请用 database.line_charge_cents / charge_from_lines。
    """
    if None in (quantity, refund_cents, final_cents):
        return []
    expected = int(refund_cents) * int(quantity)
    if int(final_cents) == expected:
        return []
    tag = f"{label}：" if label else ""
    return [Issue("FINAL_MISMATCH", row_no,
                  f"{tag}每份返款 {refund_cents / 100:.2f} × {quantity} = {expected / 100:.2f}，"
                  f"但记录为 {final_cents / 100:.2f}",
                  int(final_cents) - expected, {})]


@dataclass
class Reconcile:
    status: str
    diff_cents: int
    control_cents: int
    detail_cents: int
    limit_cents: int
    reason: str = ""

    @property
    def ok(self):
        return self.status == PASS


def reconcile(control_cents, detail_cents, abs_limit_cents=100, rel_limit="0.0003"):
    """控制总额 vs 明细合计。

    control_cents 必须来自明细之外的独立来源（收银日结、POS 汇总、渠道对账单）。
    阈值取「绝对额」与「相对比例」的较大者：小额台账不至于因为 1 分钱报警，
    大额台账也不会因为比例小就放过几十块的差额。
    """
    diff = int(control_cents) - int(detail_cents)
    limit = max(int(abs_limit_cents), int(abs(Decimal(int(control_cents)) * Decimal(rel_limit))))
    if diff == 0:
        return Reconcile(PASS, diff, control_cents, detail_cents, limit, "总额与明细一致")
    if abs(diff) <= limit:
        return Reconcile(WARN, diff, control_cents, detail_cents, limit,
                         f"差额 {diff / 100:+.2f} 在容差 {limit / 100:.2f} 内")
    reason = (f"差额 {diff / 100:+.2f} 超出容差 {limit / 100:.2f}")
    if diff < 0:
        reason += "；明细大于总额，优先排查重复计入或多计"
    else:
        reason += "；明细小于总额，优先排查漏行、跳行或合计行被误删"
    return Reconcile(FAIL, diff, control_cents, detail_cents, limit, reason)


def money_chain(quantity, unit_price_cents, refund_cents):
    """金额链路自动计算：返回 (应收合计, 返款合计)。所有派生金额只从这条链路出。"""
    quantity = int(quantity or 0)
    return int(unit_price_cents or 0) * quantity, int(refund_cents or 0) * quantity


def validate_line(quantity, unit_price_cents, final_cents, row_no=0, label=""):
    """单条明细的金额校验：界面录入、数据库写入、批量导入共用这一套规则。

    v1.12 起「折后」由人工直接填写——它是给检查科室的诊断费/返款，按每个人的
    折扣比例而定，软件算不出来，也不能拿它去反推单价。所以这里只校验三个数
    本身是否成立，不再校验「折后 = 每份返款 × 数量」这类派生关系。

    与 check_amount 的分工：check_amount 面对的是 Excel 单元格原始值（可能缺列、
    可能是文本、可能是"折扣"语义），负责把脏输入翻译成问题码；validate_line 面对
    的是已经解析成"分"的数值，是写库前的最后一道闸。

    返回 (issues, blocked)：
      blocked=True  行本身不成立（数量非正），任何路径都不该写库；
      issues 非空   金额可疑，交互录入要当场提示，批量导入要挂 pending 待查。
    """
    tag = f"{label}：" if label else ""
    quantity = int(quantity or 0)
    price = int(unit_price_cents or 0)
    final = int(final_cents or 0)
    if quantity <= 0:
        return [Issue("QUANTITY_INVALID", row_no,
                      f"{tag}数量必须大于 0，当前为 {quantity}", 0, {})], True
    issues = []
    if price < 0:
        issues.append(Issue("NEG_AMOUNT", row_no,
                            f"{tag}收费单价为负 {price / 100:.2f}", price, {}))
    if final < 0:
        issues.append(Issue("NEG_AMOUNT", row_no,
                            f"{tag}折后金额为负 {final / 100:.2f}", final, {}))
    return issues, False


def suspect_issues(issues):
    """从问题列表里挑出需要人工确认的（REVIEW 级）。INFO 只记账不阻断。"""
    return [i for i in issues if i.severity == REVIEW]
