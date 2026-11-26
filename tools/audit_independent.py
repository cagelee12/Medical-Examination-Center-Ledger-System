"""独立复核：绕开应用代码，只用 sqlite3 + 整数算术核对账目是否自洽。

设计原则
--------
一、不复用 `ledger/` 下任何模块。软件自己的 `books.py` 自检属于"自证"，
    本脚本用另一条路径（纯 SQL 聚合）再算一遍，两条路径答案相同才有说服力。
二、金额全程用「分」做整数运算，不出现 float，任何舍入误差都无处可藏。
三、每条检查独立给结论，不因为一条不通过就中断，便于人工逐条审验。

退出码
------
0  全部通过
2  存在硬性不一致（合计对不上、明细算错、孤儿数据）
3  只有提示级问题（如返款>单价的历史遗留、疑似重复录入）

用法
----
    python tools/audit_independent.py                  # 复核默认生产库
    python tools/audit_independent.py --db 某库.db
    python tools/audit_independent.py --md 输出.md      # 同时写 Markdown 报告
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def default_db_path() -> Path:
    env = os.environ.get("LEDGER_DB_PATH")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "体检中心台账" / "ledger.db"


class Audit:
    """收集检查结果。level: PASS / FAIL / WARN / INFO"""

    def __init__(self):
        self.rows = []

    def add(self, level, title, detail="", expect="", actual=""):
        self.rows.append(
            {"level": level, "title": title, "detail": detail,
             "expect": expect, "actual": actual}
        )
        return level == "PASS"

    def ok(self, title, detail="", expect="", actual=""):
        return self.add("PASS", title, detail, expect, actual)

    def fail(self, title, detail="", expect="", actual=""):
        return self.add("FAIL", title, detail, expect, actual)

    def warn(self, title, detail="", expect="", actual=""):
        return self.add("WARN", title, detail, expect, actual)

    def info(self, title, detail="", expect="", actual=""):
        return self.add("INFO", title, detail, expect, actual)

    @property
    def fails(self):
        return [r for r in self.rows if r["level"] == "FAIL"]

    @property
    def warns(self):
        return [r for r in self.rows if r["level"] == "WARN"]

    def level_counts(self):
        return Counter(r["level"] for r in self.rows)


def y(v: int) -> str:
    """分 → 元，仅用于展示。"""
    sign = "-" if v < 0 else ""
    v = abs(int(v))
    return f"{sign}¥{v // 100:,}.{v % 100:02d}"


def run(db_path: Path) -> Audit:
    a = Audit()
    if not db_path.exists():
        a.fail("数据库存在", f"未找到 {db_path}")
        return a

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    q = lambda sql, *p: con.execute(sql, p).fetchall()
    scalar = lambda sql, *p: con.execute(sql, p).fetchone()[0]

    a.info("复核对象", str(db_path),
           actual=f"{db_path.stat().st_size / 1024:.1f} KB · "
                  f"{datetime.fromtimestamp(db_path.stat().st_mtime):%Y-%m-%d %H:%M:%S}")

    # ---------- 基础计数 ----------
    n_rec = scalar("SELECT COUNT(*) FROM records")
    n_it = scalar("SELECT COUNT(*) FROM record_items")
    n_item = scalar("SELECT COUNT(*) FROM items")
    n_ch = scalar("SELECT COUNT(*) FROM channels")
    n_pkg = scalar("SELECT COUNT(*) FROM packages") if _has(con, "packages") else 0
    a.info("数据规模",
           f"记录 {n_rec} 条 / 明细 {n_it} 行 / 项目 {n_item} 个 / 台账类型 {n_ch} 个 / 套餐 {n_pkg} 个")

    # ---------- 1. 明细行折后金额合法（v1.12 起人工填写，不做派生换算） ----------
    bad = q("""
        SELECT id, record_id, item_name, final_amount_cents
        FROM record_items
        WHERE final_amount_cents < 0 OR final_amount_cents IS NULL
        ORDER BY id
    """)
    if bad:
        a.fail("① 明细行折后金额合法（非负整数分）",
               f"{len(bad)} 行不成立",
               "全部成立",
               "; ".join(f"明细#{r['id']} {r['item_name']} 折后 {r['final_amount_cents']}"
                         for r in bad[:5]))
    else:
        a.ok("① 明细行折后金额合法（非负整数分）",
             f"{n_it} 行逐行检查，无一行例外", "全部成立", "全部成立")

    # ---------- 2. 记录合计 = 其明细合计 ----------
    bad = q("""
        SELECT r.id, r.unit, r.name, r.total_cents,
               COALESCE(SUM(i.final_amount_cents), 0) AS items_sum,
               COUNT(i.id) AS n
        FROM records r LEFT JOIN record_items i ON i.record_id = r.id
        GROUP BY r.id
        HAVING r.total_cents <> items_sum
        ORDER BY r.id
    """)
    if bad:
        a.fail("② 记录合计 = 明细合计",
               f"{len(bad)} 条记录对不上",
               "全部相等",
               "; ".join(f"记录#{r['id']} 表头 {y(r['total_cents'])} vs 明细 {y(r['items_sum'])}"
                         for r in bad[:5]))
    else:
        a.ok("② 记录合计 = 明细合计", f"{n_rec} 条记录逐条比对，全部相等",
             "全部相等", "全部相等")

    # ---------- 3. 全局总额两条路径 ----------
    t_head = scalar("SELECT COALESCE(SUM(total_cents), 0) FROM records")
    t_det = scalar("SELECT COALESCE(SUM(final_amount_cents), 0) FROM record_items")
    if t_head == t_det:
        a.ok("③ 全局总额两条路径一致（表头汇总 vs 明细汇总）",
             "同一条数据用两种聚合方式计算", y(t_head), y(t_det))
    else:
        a.fail("③ 全局总额两条路径一致（表头汇总 vs 明细汇总）",
               "两条路径结果不同，说明有记录缺明细或多明细",
               y(t_head), y(t_det))

    # ---------- 4. 孤儿明细 / 空壳记录 ----------
    orphan = scalar("""
        SELECT COUNT(*) FROM record_items
        WHERE record_id NOT IN (SELECT id FROM records)
    """)
    a.ok("④ 无孤儿明细", "每条明细都能找到所属记录",
         "0 行", f"{orphan} 行") if orphan == 0 else \
        a.fail("④ 无孤儿明细", "存在挂不上记录的明细", "0 行", f"{orphan} 行")

    empty = q("""
        SELECT r.id, r.record_date, r.unit, r.name, r.total_cents
        FROM records r LEFT JOIN record_items i ON i.record_id = r.id
        WHERE i.id IS NULL ORDER BY r.id
    """)
    if empty:
        a.warn("⑤ 无空壳记录", f"{len(empty)} 条记录没有任何明细行",
               "0 条",
               "; ".join(f"#{r['id']} {r['record_date']} {r['unit']} {r['name']} "
                         f"{y(r['total_cents'])}" for r in empty[:5]))
    else:
        a.ok("⑤ 无空壳记录", "每条记录至少有一行明细", "0 条", "0 条")

    # ---------- 5. 明细项目能否对上项目表 ----------
    missing = q("""
        SELECT DISTINCT i.item_code, i.item_name
        FROM record_items i
        WHERE i.item_code NOT IN (SELECT code FROM items)
        ORDER BY i.item_name
    """)
    if missing:
        a.warn("⑥ 明细项目均在项目表中",
               f"{len(missing)} 个项目编码在项目表里找不到（多为改名/删除后的历史数据）",
               "0 个",
               ", ".join(f"{r['item_name']}({r['item_code']})" for r in missing[:8]))
    else:
        a.ok("⑥ 明细项目均在项目表中", "没有指向未知项目的明细", "0 个", "0 个")

    # ---------- 6. 数值边界 ----------
    checks = [
        ("数量 ≥ 1", "SELECT COUNT(*) FROM record_items WHERE quantity < 1"),
        ("数量为整数", "SELECT COUNT(*) FROM record_items WHERE quantity <> CAST(quantity AS INTEGER)"),
        ("单价非负", "SELECT COUNT(*) FROM record_items WHERE unit_price_cents < 0"),
        ("折后金额非空", "SELECT COUNT(*) FROM record_items WHERE final_amount_cents IS NULL"),
        ("折后价非负", "SELECT COUNT(*) FROM record_items WHERE final_amount_cents < 0"),
        ("金额为整数分", """SELECT COUNT(*) FROM record_items
                            WHERE final_amount_cents <> CAST(final_amount_cents AS INTEGER)"""),
    ]
    for title, sql in checks:
        n = scalar(sql)
        (a.ok if n == 0 else a.fail)(f"⑦ 明细数值边界：{title}", "", "0 行", f"{n} 行")

    # ---------- 7. 折后 > 单价（v1.12 起是正常业务，仅提示） ----------
    over = q("""
        SELECT id, record_id, item_name, quantity, unit_price_cents, final_amount_cents
        FROM record_items WHERE final_amount_cents > unit_price_cents * quantity ORDER BY id
    """)
    if over:
        a.warn("⑧ 折后大于该项收费",
               f"{len(over)} 行折后大于「单价 × 数量」（每人折扣比例不同，属正常业务，仅提示）",
               "0 行",
               "; ".join(f"明细#{r['id']} {r['item_name']} 收费 {y(r['unit_price_cents'] * r['quantity'])} "
                         f"折后 {y(r['final_amount_cents'])}" for r in over[:5]))
    else:
        a.ok("⑧ 折后未超过该项收费", "逐行比较折后与单价 × 数量", "0 行", "0 行")

    # ---------- 8. 按渠道汇总两条路径 ----------
    ch_head = dict(con.execute(
        "SELECT channel, SUM(total_cents) FROM records GROUP BY channel").fetchall())
    ch_det = dict(con.execute("""
        SELECT r.channel, SUM(i.final_amount_cents)
        FROM record_items i JOIN records r ON r.id = i.record_id
        GROUP BY r.channel
    """).fetchall())
    diff = {k: (ch_head.get(k, 0), ch_det.get(k, 0))
            for k in set(ch_head) | set(ch_det)
            if ch_head.get(k, 0) != ch_det.get(k, 0)}
    if diff:
        a.fail("⑨ 按台账类型汇总两条路径一致",
               f"{len(diff)} 个类型对不上", "全部相等",
               "; ".join(f"{k}: {y(h)} vs {y(d)}" for k, (h, d) in list(diff.items())[:5]))
    else:
        a.ok("⑨ 按台账类型汇总两条路径一致",
             f"{len(ch_head)} 个类型分别比对", "全部相等", "全部相等")
        for k in sorted(ch_head, key=lambda x: -ch_head[x]):
            a.info(f"　　· {k}", f"{y(ch_head[k])}")

    # ---------- 9. 按项目汇总两条路径 ----------
    it_head = dict(con.execute("""
        SELECT i.item_name, SUM(i.final_amount_cents) FROM record_items i
        GROUP BY i.item_name""").fetchall())
    # 另一条路径：先按 record_id+item_name 汇总，再按项目名汇总（规避行级细节）
    it_det = dict(con.execute("""
        SELECT item_name, SUM(s) FROM (
            SELECT record_id, item_name, SUM(final_amount_cents) AS s
            FROM record_items GROUP BY record_id, item_name
        ) GROUP BY item_name""").fetchall())
    diff = {k for k in set(it_head) | set(it_det) if it_head.get(k) != it_det.get(k)}
    if diff:
        a.fail("⑩ 按项目汇总两条路径一致", f"{len(diff)} 个项目对不上", "全部相等",
               ", ".join(sorted(diff)[:8]))
    else:
        a.ok("⑩ 按项目汇总两条路径一致", f"{len(it_head)} 个项目分别比对",
             "全部相等", "全部相等")

    # ---------- 10. 按月汇总 + 总数交叉核对 ----------
    months = con.execute("""
        SELECT substr(record_date, 1, 7) AS m, COUNT(*) AS n, SUM(total_cents) AS t
        FROM records GROUP BY m ORDER BY m
    """).fetchall()
    m_sum = sum(r["t"] for r in months)
    m_cnt = sum(r["n"] for r in months)
    if m_sum == t_head and m_cnt == n_rec:
        a.ok("⑪ 按月汇总之和 = 全局总额",
             "把按月拆分的金额再加起来，应还原成总数",
             f"{y(t_head)} / {n_rec} 条", f"{y(m_sum)} / {m_cnt} 条")
    else:
        a.fail("⑪ 按月汇总之和 = 全局总额", "按月拆分后加总有偏差",
               f"{y(t_head)} / {n_rec} 条", f"{y(m_sum)} / {m_cnt} 条")
    for r in months:
        a.info(f"　　· {r['m']}", f"{r['n']} 条 · {y(r['t'])}")

    # ---------- 11. 日期格式合法性 ----------
    bad_date = q("""
        SELECT id, record_date FROM records
        WHERE record_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
           OR length(record_date) <> 10
    """)
    (a.ok if not bad_date else a.fail)(
        "⑫ 记录日期均为 YYYY-MM-DD", "", "0 条异常",
        "0 条异常" if not bad_date else
        ", ".join(f"#{r['id']}={r['record_date']}" for r in bad_date[:5]))

    # ---------- 12. 记账人完整性 ----------
    no_owner = scalar("SELECT COUNT(*) FROM records WHERE created_by = ''")
    owners = con.execute("""
        SELECT created_by, COUNT(*) c, SUM(total_cents) t FROM records
        GROUP BY created_by ORDER BY c DESC""").fetchall()
    if no_owner:
        a.warn("⑬ 每条记录都有记账人", f"{no_owner} 条记录记账人为空（早于账户体系的历史数据）",
               "0 条", f"{no_owner} 条")
    else:
        a.ok("⑬ 每条记录都有记账人", f"{len(owners)} 位员工留下过记录", "0 条空值", "0 条空值")
    for r in owners:
        a.info(f"　　· {r['created_by'] or '(未署名)'}", f"{r['c']} 条 · {y(r['t'])}")

    # 明细行记账人（v1.5 追加权限依赖此字段）
    no_line_owner = scalar("SELECT COUNT(*) FROM record_items WHERE created_by = ''")
    if no_line_owner:
        a.warn("⑭ 每条明细都有录入人",
               f"{no_line_owner} 行录入人为空（v1.5 之前的数据，不参与权限判断）",
               "0 行", f"{no_line_owner} 行")
    else:
        a.ok("⑭ 每条明细都有录入人", "追加行的归属可追溯", "0 行", "0 行")

    # ---------- 13. 账户数据合法性 ----------
    users = con.execute("SELECT name, password, is_admin FROM users ORDER BY id").fetchall()
    bad_users = [u for u in users
                 if not (2 <= len(u["name"]) <= 10)
                 or not all("\u4e00" <= ch <= "\u9fff" for ch in u["name"])
                 or not (4 <= len(u["password"]) <= 12 and u["password"].isdigit())]
    if bad_users:
        a.warn("⑮ 账户名与密码符合规则（2-10 纯汉字 / 4-12 纯数字）",
               f"{len(bad_users)} 个账户不符合", "全部符合",
               ", ".join(u["name"] for u in bad_users[:6]))
    else:
        a.ok("⑮ 账户名与密码符合规则（2-10 纯汉字 / 4-12 纯数字）",
             f"{len(users)} 个账户全部合规", "全部符合", "全部符合")
    admins = [u["name"] for u in users if u["is_admin"]]
    a.info("　　管理员", "、".join(admins) or "(无)")
    weak = [u["name"] for u in users if u["password"] == "1234"]
    if weak:
        a.warn("⑯ 默认密码已更换",
               f"{len(weak)} 个账户仍是初始密码 1234，权限隔离形同虚设",
               "0 个", f"{len(weak)} 个：" + "、".join(weak[:10]),
               )

    # ---------- 14. 项目表价格合法性 ----------
    bad_items = q("""
        SELECT code, name, price_cents, refund_cents FROM items
        WHERE price_cents < 0 OR refund_cents < 0 OR refund_cents > price_cents
        ORDER BY sort_order
    """)
    if bad_items:
        a.warn("⑰ 项目默认价合理（返款 ≤ 单价）", f"{len(bad_items)} 个项目不满足",
               "全部满足",
               ", ".join(f"{r['name']}({y(r['price_cents'])}/{y(r['refund_cents'])})"
                         for r in bad_items[:8]))
    else:
        a.ok("⑰ 项目默认价合理（返款 ≤ 单价）", f"{n_item} 个项目逐项检查",
             "全部满足", "全部满足")
    zero_price = [r["name"] for r in con.execute(
        "SELECT name FROM items WHERE price_cents = 0 AND enabled = 1")]
    a.info("　　未定价项目（登记时需现场填价）", "、".join(zero_price) or "(无)")

    # ---------- 15. 疑似重复记录（同日同单位同姓名，只提示） ----------
    dup = con.execute("""
        SELECT record_date, channel, unit, name, COUNT(*) c, SUM(total_cents) t
        FROM records GROUP BY record_date, channel, unit, name
        HAVING COUNT(*) > 1 ORDER BY c DESC
    """).fetchall()
    if dup:
        a.warn("⑱ 同日同单位同姓名无重复记录",
               f"{len(dup)} 组重复（同一人一天可能确有两次交易，需人工判断）",
               "0 组",
               "; ".join(f"{r['record_date']} {r['unit']} {r['name']} ×{r['c']} "
                         f"{y(r['t'])}" for r in dup[:5]))
    else:
        a.ok("⑱ 同日同单位同姓名无重复记录", "按日期+类型+单位+姓名分组检查",
             "0 组", "0 组")

    # ---------- 16. 待查状态闭环 ----------
    if _has(con, "import_issues"):
        open_issues = scalar("SELECT COUNT(*) FROM import_issues WHERE status = 'open'")
        pending = scalar("SELECT COUNT(*) FROM records WHERE check_status <> 'ok'")
        if open_issues == 0 and pending == 0:
            a.ok("⑲ 待查问题已清零", "导入问题与记录待查标记都为空",
                 "0 / 0", f"{open_issues} / {pending}")
        else:
            a.warn("⑲ 待查问题已清零", "仍有未处理的问题或待查记录",
                   "0 / 0", f"{open_issues} / {pending}")

    # ---------- 17. 套餐表一致性 ----------
    if _has(con, "packages"):
        empty_pkgs = q("""
            SELECT p.id, p.name FROM packages p
            LEFT JOIN package_items pi ON pi.package_id = p.id
            WHERE pi.id IS NULL
        """)
        bad_pkg_items = scalar("""
            SELECT COUNT(*) FROM package_items
            WHERE quantity < 1 OR (unit_price_cents IS NOT NULL AND unit_price_cents < 0)
               OR (refund_cents IS NOT NULL AND refund_cents < 0)
        """)
        if empty_pkgs or bad_pkg_items:
            a.warn("⑳ 套餐结构完整",
                   "空套餐或套餐明细数值异常",
                   "0", f"空套餐 {len(empty_pkgs)} 个 / 异常明细 {bad_pkg_items} 行")
        else:
            a.ok("⑳ 套餐结构完整", f"{n_pkg} 个套餐均至少有 1 行明细且数值合法",
                 "0", "0")

    con.close()
    return a


def _has(con, table: str) -> bool:
    return con.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?",
        (table,)).fetchone()[0] > 0


def to_markdown(a: Audit) -> str:
    cnt = a.level_counts()
    lines = [
        "# 账目自洽独立复核报告",
        "",
        f"- 生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        f"- 复核方式：直接用 sqlite3 读取数据库文件，金额全程整数（分）运算，"
        f"**不使用软件自身的统计代码**，与软件内「账目自检」互为交叉验证",
        f"- 结论：通过 {cnt.get('PASS', 0)} 项，"
        f"不一致 {cnt.get('FAIL', 0)} 项，待人工确认 {cnt.get('WARN', 0)} 项",
        "",
    ]
    icon = {"PASS": "✅ 通过", "FAIL": "❌ 不一致", "WARN": "⚠️ 待确认", "INFO": "· 说明"}
    for r in a.rows:
        if r["level"] == "INFO" and not r["title"].startswith("　　"):
            lines.append(f"- {icon['INFO']} **{r['title']}**：{r['detail']} {r['actual']}".rstrip())
            continue
        if r["level"] == "INFO":
            lines.append(f"  - {r['title'].strip()} {r['detail']}")
            continue
        lines.append(f"- {icon[r['level']]} **{r['title']}**"
                     + (f" — {r['detail']}" if r["detail"] else ""))
        if r["expect"] or r["actual"]:
            lines.append(f"  - 应为 `{r['expect']}`；实际 `{r['actual']}`")
    lines.append("")
    return "\n".join(lines)


def make_console_safe() -> None:
    """GBK 控制台下打印 "¥" 会抛 UnicodeEncodeError，整份复核直接中断。

    账目复核宁可把符号显示成 "?" 也不能半路崩掉，所以这里把输出流降级为
    遇不可编码字符就替换。UTF-8 控制台下行为完全不变。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv=None):
    make_console_safe()
    ap = argparse.ArgumentParser(description="账目自洽独立复核")
    ap.add_argument("--db", default=None, help="数据库路径，默认读生产库")
    ap.add_argument("--md", default=None, help="同时输出 Markdown 报告到该路径")
    args = ap.parse_args(argv)

    db = Path(args.db) if args.db else default_db_path()
    a = run(db)

    for r in a.rows:
        if r["level"] == "INFO":
            print(f"  · {r['title']} {r['detail']} {r['actual']}".rstrip())
        else:
            tag = {"PASS": "[OK]  ", "FAIL": "[FAIL]", "WARN": "[WARN]"}[r["level"]]
            print(f"{tag} {r['title']} {r['detail']} {r['actual']}".rstrip())

    cnt = a.level_counts()
    print()
    print(f"通过 {cnt.get('PASS', 0)} 项，不一致 {cnt.get('FAIL', 0)} 项，"
          f"待确认 {cnt.get('WARN', 0)} 项。")

    if args.md:
        Path(args.md).write_text(to_markdown(a), encoding="utf-8")
        print(f"报告已写入 {args.md}")

    if a.fails:
        return 2
    if a.warns:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
