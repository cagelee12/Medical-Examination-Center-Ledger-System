# -*- coding: utf-8 -*-
"""登记页草稿：一单明细的唯一维护者。

为什么要有这个类
----------------
录入页的明细状态以前散在十几处手工维护（append、替换、del、整体赋值），
每个地方都要自己记得同步「行 id / from_package / 待删列表」。忘一处就变成：

  · 连点「立即保存」多插几行 —— 保存后没把库里的 id 回填到界面行
  · 补录把已删记录的行带进另一条账 —— 搬行时没清 id
  · 套餐行被重复计价 80 → 174 —— 重建行时丢了 from_package 标记

现在这些增删改都走这一个类，界面层只调方法，不再直接动列表。
不依赖 Qt，可以直接用 unittest 测。
"""
from __future__ import annotations

from .database import charge_from_lines, line_charge_key, line_final_cents


class EntryDraft:
    """正在录入的一单：明细行 + 它们与库的对应关系。

    字段含义：
        record_id    正在编辑的记录 id；None 表示还没入库的新单
        lines        明细行（字典），每行可能带 id（已入库）或为 None（新增）
        deleted_ids  保存时要删掉的明细行 id（只能属于 record_id）
        charge_cents 套餐打包价；None 表示按明细单价合计
        package_name 套用的套餐名
        is_new_session 本次是不是从空页新录的一笔（自动保存会把 record_id 填上，
                      不能只靠 record_id 判断"新建"）
    """

    def __init__(self):
        self.record_id = None
        self.lines: list[dict] = []
        self.deleted_ids: list[int] = []
        self.charge_cents = None
        self.package_name = ""
        self.is_new_session = True

    # ---------- 生命周期 ----------

    def reset(self):
        """清空成"新的一单"。保存成功后走这里。"""
        self.record_id = None
        self.lines = []
        self.deleted_ids = []
        self.charge_cents = None
        self.package_name = ""
        self.is_new_session = True

    def load(self, record):
        """载入一条已有记录，保留行 id 与来源标记（改行时靠它们对齐库）。"""
        self.record_id = record["id"]
        self.is_new_session = False
        self.deleted_ids = []
        self.charge_cents = record.get("charge_cents")
        self.package_name = record.get("package_name") or ""
        self.lines = [
            {
                "id": row["id"],
                "code": row["item_code"],
                "quantity": row["quantity"],
                "unit_price_cents": row["unit_price_cents"],
                "final_amount_cents": row["final_amount_cents"],
                # 行实收：没单独填过是 NULL（按单价 × 数量），填过就照它
                "charge_cents": (row.get("charge_cents") if isinstance(row, dict)
                                 else row["charge_cents"] if "charge_cents" in row.keys()
                                 else None),
                "created_by": (row.get("created_by") if isinstance(row, dict)
                               else row["created_by"] if "created_by" in row.keys() else "")
                or record.get("created_by") or "",
                "from_package": bool(row.get("from_package"))
                if isinstance(row, dict)
                else bool(row["from_package"]) if "from_package" in row.keys() else False,
            }
            for row in record["items"]
        ]

    # ---------- 明细行的增删改 ----------

    def add(self, line):
        """加一行。新行一律不带 id —— 带着别人的行号会被当成"已有明细"。

        返回 True 表示加进去了；与现有行完全重复时返回 False（调用方负责提示）。
        """
        if any(self.same_line(existing, line) for existing in self.lines):
            return False
        item = dict(line)
        item["id"] = None
        self.lines.append(item)
        return True

    def replace(self, index, line):
        """替换一行，保住原来的 id 与 from_package。

        「更新选中行」曾经把这两样都丢了：id 丢了导致下次保存多插一行，
        from_package 丢了导致套餐行被按单价再算一遍（80 变 174）。
        """
        old = self.lines[index]
        item = dict(line)
        item["id"] = old.get("id")
        item["from_package"] = bool(old.get("from_package"))
        item["created_by"] = item.get("created_by") or old.get("created_by") or ""
        self.lines[index] = item
        return item

    def remove(self, index):
        """删一行。已经入库的行记进待删列表，保存时一起删。"""
        line = self.lines.pop(index)
        if line.get("id") is not None:
            self.deleted_ids.append(line["id"])
        return line

    def extend_pending(self, pending):
        """并入"待追加的新行"（补录时从别的页面带过来的）。

        一律按新行处理：id 必须清掉，绝不把原记录的行号带进目标记录。
        """
        added = []
        for line in pending:
            item = dict(line)
            item["id"] = None
            # 套餐标记也要清：目标记录有自己的打包价，搬过来的项目若还标着"套餐内"，
            # 就会被那条账的打包价吞掉——等于白送一项。补录只带项目，不带套餐价。
            item.pop("from_package", None)
            self.lines.append(item)
            added.append(item)
        return added

    # ---------- 保存后的回填 ----------

    def mark_saved(self, items):
        """保存成功后，把库里的行 id 回填到界面行上；待删列表清空。

        按「项目 + 数量 + 单价 + 折后 + 实收」整行签名匹配而不是按位置：
        编辑过的记录里，库里按 id 排序、界面按录入顺序，位置经常对不上，按位置配会发错行。

        **实收必须进键**：同一项目、同数量、同单价、同折后，只有实收不同的两行
        是合法的两条（一个人医保价、一个人自费价）。少了这一项，两行会命中同一个
        池子按 pop(0) 领 id，顺序一旦不一致就把 id 互换了——下一次保存就把钱写到
        对侧，金额变了却不报错。
        """
        pool: dict[tuple, list] = {}
        for row in items:
            key = (row["item_code"], row["quantity"], row["unit_price_cents"],
                   row["final_amount_cents"], line_charge_key(row))
            pool.setdefault(key, []).append(row)

        for line in self.lines:
            if line.get("id") is not None:
                continue
            key = (line["code"], int(line["quantity"]),
                   int(line.get("unit_price_cents", 0)), line_final_cents(line),
                   line_charge_key(line))
            candidates = pool.get(key)
            if not candidates:
                continue
            row = candidates.pop(0)
            line["id"] = row["id"]
            line["created_by"] = row.get("created_by") or line.get("created_by") or ""

        self.deleted_ids = []
        return self

    def clear_deleted(self):
        self.deleted_ids = []

    def clear_package(self):
        """取消套餐打包价：行全部保留，改成按明细单价结算。

        套餐价一旦套上，以前没有任何地方能把它清回 None——套错、或者把套餐项目
        删光之后，实收一直停在打包价（80 元的单就算改成一堆 200 元的项目也还是 80）。
        """
        self.charge_cents = None
        self.package_name = ""
        for line in self.lines:
            line.pop("from_package", None)
        return self

    def has_package_line(self):
        """当前是否还有"套餐带出来"的明细行。"""
        return any(line.get("from_package") for line in self.lines)

    # ---------- 查询与合计 ----------

    @staticmethod
    def same_line(first, second):
        """两行是不是完全同一条：项目、数量、单价、折后、实收都相同。

        用来拦"手滑点两次添加"。**只比项目代码是不够的**：同一项目允许多行
        （彩超按部位、化验按组套）；反过来，项目/数量/单价/折后都相同、只有实收
        不同（同一项目两个人折扣不同）也是两笔，不能当重复吃掉。
        """
        return (
            first.get("code") == second.get("code")
            and int(first.get("quantity") or 0) == int(second.get("quantity") or 0)
            and int(first.get("unit_price_cents") or 0) == int(second.get("unit_price_cents") or 0)
            and line_final_cents(first) == line_final_cents(second)
            and EntryDraft._charge_key(first) == EntryDraft._charge_key(second)
        )

    @staticmethod
    def _charge_key(line):
        """行实收的归一值（与 database.line_charge_key 同一实现，口径只有一处）。"""
        return line_charge_key(line)

    def total_charge(self):
        """这一单实收。口径只有一处：database.charge_from_lines。"""
        return charge_from_lines(self.charge_cents, self.lines)

    def total_final(self):
        """折后合计（给科室的诊断费，人工填写，不派生）。"""
        return sum(line_final_cents(x) for x in self.lines)

    def total_gross(self):
        """收费合计（单价 × 数量），不含套餐打折。"""
        return sum(int(x.get("unit_price_cents", 0)) * int(x["quantity"]) for x in self.lines)

    # ---------- 一致性自检（测试与排错用） ----------

    def problems(self, db):
        """返回当前状态与库对不上的地方；空列表表示一致。

        这些不变量一旦被破坏，用户手里就会变成"账目翻倍""带出旧项目""保存不了"。
        """
        issues = []
        own_ids = set()
        if self.record_id is not None:
            try:
                own_ids = {row["id"] for row in db.get_record(self.record_id)["items"]}
            except ValueError:
                issues.append(f"record_id={self.record_id} 指向的记录不存在")

        for index, line in enumerate(self.lines, start=1):
            line_id = line.get("id")
            if line_id is not None and line_id not in own_ids:
                issues.append(f"第 {index} 行 id={line_id} 不属于记录 #{self.record_id}")
        for line_id in self.deleted_ids:
            if line_id not in own_ids:
                issues.append(f"待删 id={line_id} 不属于记录 #{self.record_id}")
        known = [x for x in self.lines if x.get("id") is not None]
        if self.record_id is not None and len(known) > len(own_ids):
            issues.append(f"带 id 的行 {len(known)} 条，库里只有 {len(own_ids)} 条")
        return issues
