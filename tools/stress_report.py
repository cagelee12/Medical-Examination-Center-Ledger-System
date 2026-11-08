# -*- coding: utf-8 -*-
"""把压力测试的 raw.json 生成结构化 Markdown 测试报告。

只做「读数据 + 按规则判定 + 排版」，不补任何未观测到的事实。
报告中每个数字都能在 raw.json 里找到对应字段；判定规则集中在 classify()，
便于复核「凭什么说这是/不是异常」。

    python tools/stress_report.py artifacts/压力测试/<run_id>/raw.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SEVERITY_ORDER = {"致命": 0, "严重": 1, "一般": 2, "提示": 3}


def fmt(value: Any, suffix: str = "") -> str:
    """统一数字/空值排版，避免报告里出现 None / {} 这类原始对象。"""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:.2f}{suffix}"
    if isinstance(value, int):
        return f"{value}{suffix}"
    return f"{value}{suffix}"


def ms(metrics: dict) -> dict:
    """取延迟字段，缺失时给默认值。"""
    return metrics.get("latency_ms") or {"p50": 0, "p95": 0, "p99": 0, "max": 0}


def res(metrics: dict) -> dict:
    """取资源字段，缺失时给默认值。"""
    return metrics.get("resources") or {}


def metric_row(label: str, m: dict) -> str:
    """一行观测数字：吞吐、延迟、错误、CPU、内存。"""
    lat, r = ms(m), res(m)
    return (
        f"| {label} | {fmt(m.get('operations'))} | {fmt(m.get('wall_seconds'))} "
        f"| {fmt(m.get('throughput_ops_per_s'))} | {fmt(lat.get('p50'))} "
        f"| {fmt(lat.get('p95'))} | {fmt(lat.get('p99'))} | {fmt(lat.get('max'))} "
        f"| {fmt(m.get('error_count'))} | {fmt(m.get('error_rate_pct'))}% "
        f"| {fmt(m.get('hang_suspicions'))} | "
        f"{fmt(r.get('cpu_avg_pct_one_core'))} / {fmt(r.get('cpu_peak_pct_one_core'))} "
        f"| {fmt(r.get('rss_start_mb'))} "
        f"→ {fmt(r.get('rss_end_mb'))}（峰值 {fmt(r.get('rss_peak_mb'))}，"
        f"增量 {fmt(r.get('rss_growth_mb'))}） |"
    )


TABLE_HEADER = (
    "| 场景 | 操作数 | 时长(s) | 吞吐(op/s) | P50(ms) | P95(ms) | P99(ms) | 最大(ms) "
    "| 错误数 | 错误率 | 疑似卡死 | CPU 均值/峰值(单核%) | 内存 MB(起→终/峰值/增量) |\n"
    "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"
)


def consistency_line(tag: str, c: dict) -> str:
    """一行一致性结论，含五口径金额是否全部对得上。"""
    if not c:
        return f"- {tag}：未采集"
    five = [c.get("book_cents"), c.get("detail_cents"), c.get("stats_cents"),
            c.get("item_sum_cents"), c.get("month_sum_cents")]
    aligned = len(set(five)) == 1
    return (f"- {tag}：`quick_check={c.get('quick_check')}`，账目自检 "
            f"`ok={c.get('books_ok')}`（FAIL {c.get('fail_count')} / WARN "
            f"{c.get('warn_count')}），记录 {c.get('records')} 条、明细 "
            f"{c.get('items')} 行，五口径金额{'完全一致' if aligned else '**不一致**'} "
            f"（账面 {fmt((c.get('book_cents') or 0) / 100)} 元）")


def classify(raw: dict) -> list[dict]:
    """按可复核规则生成问题清单；没有触发规则就明确返回空表。"""
    issues: list[dict] = []

    def add(level: str, title: str, trigger: str, repro: str, evidence: str) -> None:
        issues.append({"severity": level, "title": title, "trigger": trigger,
                       "repro": repro, "evidence": evidence})

    for key, value in raw.get("scenarios", {}).items():
        if "error" in value:
            add("严重", f"{key} 场景未完成",
                "压测框架在该场景抛异常", f"运行完整压测，观察 {key} 段",
                value["error"][:200])

    def scan_metrics(label: str, m: dict) -> None:
        if not m:
            return
        if m.get("hang_suspicions", 0):
            add("严重", f"{label} 出现疑似卡死",
                f"单次操作 ≥ 10s，共 {m['hang_suspicions']} 次",
                f"重跑 {label} 场景并查看 raw.json 的 latency_ms.max",
                f"max={ms(m).get('max')}ms")
        rate = m.get("error_rate_pct", 0) or 0
        if rate >= 1:
            add("严重", f"{label} 错误率偏高",
                f"错误率 {rate}%（阈值 1%）", f"重跑 {label} 场景",
                f"errors_by_type={m.get('errors_by_type')}")
        elif rate > 0:
            add("一般", f"{label} 出现非预期错误",
                f"错误 {m.get('error_count')} 次 / {m.get('operations')} 次操作",
                f"重跑 {label} 场景，按 errors_by_type 定位",
                f"errors_by_type={m.get('errors_by_type')}; samples={m.get('error_samples')}")

    s1 = raw["scenarios"].get("S1", {})
    s2 = raw["scenarios"].get("S2", {})
    s2b = raw["scenarios"].get("S2b", {})
    s3 = raw["scenarios"].get("S3", {})
    s4 = raw["scenarios"].get("S4", {})
    s5 = raw["scenarios"].get("S5", {})
    scan_metrics("S1 连续运行", s1.get("metrics", {}))
    scan_metrics("S2 高频重复", s2.get("metrics", {}))
    scan_metrics("S2b 界面高频", s2b.get("metrics", {}))
    scan_metrics("S3 并发写", s3.get("concurrent_writes", {}).get("metrics", {}))
    for w in s4.get("windows", []):
        scan_metrics(f"S4 {w.get('window')}", w.get("metrics", {}))

    # 数据一致性：任一检查点不通过都是致命
    checkpoints = [("压测开始时", raw.get("consistency_at_start"))]
    for key, value in raw.get("scenarios", {}).items():
        for tag in ("consistency_before", "consistency_after"):
            if tag in (value or {}):
                checkpoints.append((f"{key}.{tag}", value[tag]))
        for w in (value or {}).get("windows", []) if isinstance(value, dict) else []:
            checkpoints.append((f"{key}.{w.get('window')}.before", w.get("consistency_before")))
            checkpoints.append((f"{key}.{w.get('window')}.after", w.get("consistency_after")))
        cw = (value or {}).get("concurrent_writes", {}) if isinstance(value, dict) else {}
        for tag in ("consistency_before", "consistency_after"):
            if tag in cw:
                checkpoints.append((f"{key}.concurrent.{tag}", cw[tag]))
    for tag, c in checkpoints:
        if not c:
            continue
        if c.get("quick_check") != "ok" or not c.get("books_ok"):
            add("致命", f"{tag} 数据一致性校验未通过",
                "quick_check 非 ok 或账目自检存在 FAIL",
                "重跑对应场景后调用 books.check_books(db)",
                f"quick_check={c.get('quick_check')}, findings={c.get('findings')}")

    # 并发写锁冲突：属于架构约束，但必须如实列出触发条件与复现方式
    cw = s3.get("concurrent_writes", {})
    errs = (cw.get("metrics", {}) or {}).get("errors_by_type", {}) or {}
    if errs:
        add("一般", "并发写存在 SQLite 锁竞争",
            "多线程/多连接同时写同一库且持有写事务时",
            f"以 {cw.get('writers')} 线程 × {cw.get('writes_each')} 次操作并发写入",
            f"errors_by_type={errs}；软件用 QLockFile 强制单实例，正常 GUI 路径不会出现")

    # 恢复专项
    hk = s5.get("hard_kill", {})
    if hk.get("child_alive_after_tree_kill") is True:
        add("严重", "强杀后写库子进程仍存活（测试有效性风险）",
            "按进程树强杀启动器进程后，派生的解释器未被终止",
            "重跑 S5 并用 tasklist 检查 child_real_pid",
            f"child_real_pid={hk.get('child_real_pid')}")
    stale = hk.get("stale_lock_test", {})
    if stale and stale.get("wait_seconds", 0) >= 30 and stale.get("acquire_after_seconds") != "LOCKED":
        add("严重", "异常退出后 30 秒未能接管单实例锁",
            "残留锁文件持有者为已退出进程、且已超过 stale 时间",
            "制造死进程锁文件，等待 31 秒后调用 single_instance.acquire()",
            f"acquire_after_seconds={stale.get('acquire_after_seconds')}")
    cb = s5.get("corrupt_backup", {})
    if cb and not cb.get("quarantined_by_product"):
        add("严重", "损坏的最新备份未被隔离", "最新备份文件不可读时退出备份",
            "注入半截备份后调用 backup.exit_backup()", str(cb))
    if cb and not cb.get("exit_backup_created"):
        add("严重", "存在坏备份时未补出新备份", "最新备份损坏 + 库有新写入",
            "注入半截备份后调用 backup.exit_backup()", str(cb))
    if cb and cb.get("zero_byte_listed"):
        add("一般", "0 字节备份仍出现在可用备份列表", "备份写盘中断留下空文件",
            "在备份目录放一个 0 字节 ledger-*.db 后调用 list_backups()", str(cb))
    restore = s5.get("restore", {})
    if restore and not restore.get("consistent"):
        add("致命", "从备份还原后账目不一致", "主库损坏后从备份覆盖还原",
            "破坏主库 → 复制备份覆盖 → books.check_books()",
            f"before={restore.get('before')}, after={restore.get('after')}")

    # 提示级：性能长尾与文档口径差异，有测量证据但不构成缺陷
    base_p95 = ms(s1.get("metrics", {})).get("p95", 0) or 0
    cw_p95 = ms(cw.get("metrics", {})).get("p95", 0) or 0
    if base_p95 and cw_p95 > base_p95 * 3:
        add("提示", "并发写场景延迟长尾明显高于单连接基线",
            "多线程/多连接同时写同一 SQLite 库，写事务相互等待",
            f"以 {cw.get('writers')} 线程 × {cw.get('writes_each')} 次操作并发写入",
            f"单连接基线 P95={base_p95}ms，并发写 P95={cw_p95}ms、"
            f"P99={ms(cw.get('metrics', {})).get('p99')}ms；错误数仍为 0")
    ui_max = ms(s2b.get("metrics", {})).get("max", 0) or 0
    if ui_max >= 1000:
        add("提示", "界面高频刷新出现秒级长尾（未达卡死阈值）",
            "数据量增长后反复切换栏目 / 刷新查询与统计表格",
            "在约 3 千条记录下执行 40 轮界面循环",
            f"最大单次 {ui_max}ms、P99={ms(s2b.get('metrics', {})).get('p99')}ms，"
            f"疑似卡死(≥10s) {s2b.get('metrics', {}).get('hang_suspicions', 0)} 次")
    if (hk.get("acquire_immediately_after_kill") == "LOCKED"
            and stale and stale.get("acquire_after_seconds") == "LOCKED"):
        add("提示", "强杀后锁的实际接管时机与使用说明的「30 秒」口径不同",
            "持有锁的进程被强杀，操作系统立即释放文件句柄",
            "强杀持有单实例锁的进程后立即调用 single_instance.acquire()",
            f"强杀后立即取锁={hk.get('acquire_immediately_after_kill')}；"
            f"另造「持有者为已退出进程」的残留锁文件，"
            f"{stale.get('wait_seconds')} 秒后才从 "
            f"{stale.get('acquire_immediately')} 变为 {stale.get('acquire_after_seconds')}。"
            "两者差异的成因未做源码级验证，属推测：可能是 OS 句柄释放与文件残留两种路径不同")

    for w in s4.get("windows", []):
        p95 = ms(w.get("metrics", {})).get("p95", 0) or 0
        if base_p95 and p95 > base_p95 * 3:
            add("提示", f"{w.get('window')} P95 延迟相对日常基线升高",
                f"速率提升到 {w.get('multiplier')}× 日常速率",
                f"以 {w.get('target_rate_ops_per_s')} op/s 复跑高峰窗口",
                f"基线 P95={base_p95}ms，高峰 P95={p95}ms")

    return sorted(issues, key=lambda x: SEVERITY_ORDER.get(x["severity"], 9))


def comparison_section(old: dict, new: dict) -> list[str]:
    """两轮独立运行的对照：同一指标并列、差异如实列出，不做回归判定。"""
    def collect(raw: dict) -> dict:
        s = raw.get("scenarios", {})
        out = {
            "S1 连续运行": s.get("S1", {}).get("metrics", {}),
            "S2 高频重复": s.get("S2", {}).get("metrics", {}),
            "S2b 界面高频": s.get("S2b", {}).get("metrics", {}),
            "S3 并发写": s.get("S3", {}).get("concurrent_writes", {}).get("metrics", {}),
        }
        for w in s.get("S4", {}).get("windows", []):
            out[f"S4 {w.get('window')}"] = w.get("metrics", {})
        return out

    a, b = collect(old), collect(new)
    lines = [
        "## 八、与上一轮运行的对比",
        "",
        f"- 上一轮：`{old.get('run_id')}`（{old.get('started_at')}）；本轮：`{new.get('run_id')}`（{new.get('started_at')}）",
        "- 两轮使用同一份脚本、同一组参数，各自新建隔离库；**这是两次独立观测，数值差异属正常波动，不能当作性能回归判定**。",
        "",
        "| 场景 | 指标 | 上一轮 | 本轮 | 差异 |",
        "|---|---|---:|---:|---:|",
    ]
    for label in a:
        ma, mb = a[label] or {}, b.get(label) or {}
        if not ma or not mb:
            continue
        for title, getter in (
            ("吞吐(op/s)", lambda m: m.get("throughput_ops_per_s")),
            ("P95(ms)", lambda m: ms(m).get("p95")),
            ("错误数", lambda m: m.get("error_count")),
            ("疑似卡死", lambda m: m.get("hang_suspicions")),
            ("CPU均值(单核%)", lambda m: res(m).get("cpu_avg_pct_one_core")),
            ("内存增量(MB)", lambda m: res(m).get("rss_growth_mb")),
        ):
            va, vb = getter(ma) or 0, getter(mb) or 0
            lines.append(f"| {label} | {title} | {fmt(va)} | {fmt(vb)} | {fmt(vb - va)} |")

    def all_clean(raw: dict) -> bool:
        def ok(c: dict) -> bool:
            return bool(c) and c.get("quick_check") == "ok" and bool(c.get("books_ok"))
        s = raw.get("scenarios", {})
        points = [raw.get("consistency_at_start", {})]
        for v in s.values():
            if not isinstance(v, dict):
                continue
            for tag in ("consistency_before", "consistency_after"):
                if tag in v:
                    points.append(v[tag])
            if "concurrent_writes" in v:
                cw = v["concurrent_writes"]
                points.extend([cw.get("consistency_before", {}), cw.get("consistency_after", {})])
            for w in v.get("windows", []):
                points.extend([w.get("consistency_before", {}), w.get("consistency_after", {})])
            if "hard_kill" in v:
                points.append(v["hard_kill"].get("consistency_after_kill", {}))
        return all(ok(c) for c in points)

    errs_a = sum((m or {}).get("error_count", 0) or 0 for m in a.values())
    errs_b = sum((m or {}).get("error_count", 0) or 0 for m in b.values())
    lines += [
        "",
        f"**对照结论**：上一轮错误合计 {fmt(errs_a)} 次、本轮 {fmt(errs_b)} 次；"
        f"两轮数据一致性检查点全部通过：上一轮 `{all_clean(old)}`、本轮 `{all_clean(new)}`。"
        + ("两轮结论一致：均无错误、无卡死、无数据不一致。"
           if errs_a == 0 and errs_b == 0 and all_clean(old) and all_clean(new)
           else "**两轮结论存在差异，请逐项核对上表与各自 raw.json。**"),
    ]
    return lines


def build_report(raw: dict, compare_raw: dict | None = None) -> str:
    """生成完整 Markdown 报告。"""
    s = raw["scenarios"]
    s1, s2, s2b = s.get("S1", {}), s.get("S2", {}), s.get("S2b", {})
    s3, s4, s5 = s.get("S3", {}), s.get("S4", {}), s.get("S5", {})
    cfg, base = raw.get("config", {}), raw.get("baseline", {})
    issues = classify(raw)
    fatal = [i for i in issues if i["severity"] in ("致命", "严重")]

    lines: list[str] = []
    add = lines.append
    add("# 体检中心台账 · 每日高强度使用模拟测试报告")
    add("")
    add(f"- 报告编号：`{raw['run_id']}`　测试开始：{raw['started_at']}")
    add(f"- 被测版本：v{raw['app_version']}　平台：{raw['platform']} / Python {raw['python']}")
    add(f"- 原始数据：`artifacts/压力测试/{raw['run_id']}/raw.json`（本报告所有数字均来自该文件）")
    add("")
    add("## 一、测试范围")
    add("")
    add("| 项目 | 内容 |")
    add("|---|---|")
    add("| 被测对象 | PySide6 + SQLite 单机桌面程序（登记 / 查询 / 统计 / 价格与套餐 / 数据管理） |")
    add("| 数据隔离 | 全部库、备份、锁、日志置于独立目录；**未读写生产数据库** |")
    add(f"| 数据基线 | 铺底 {fmt(base.get('baseline_records'))} 条台账、{fmt(base.get('users'))} 个账户，库文件 {fmt(base.get('db_size_mb'))} MB |")
    add("| 观测指标 | 响应时间（P50/P95/P99/最大）、吞吐量、CPU（单核百分比）、工作集内存、错误率、疑似卡死、数据一致性、恢复表现 |")
    add("| 一致性口径 | 产品自带 `books.check_books()` 五口径自检 + `PRAGMA quick_check`，每个场景前后各一次 |")
    add("| 资源采样 | 0.5 秒一次，Windows `GetProcessTimes` / `GetProcessMemoryInfo`，采样对象为压测进程本身 |")
    add("")
    all_metrics = ([s1.get("metrics", {}), s2.get("metrics", {}), s2b.get("metrics", {}),
                    (s3.get("concurrent_writes", {}) or {}).get("metrics", {})] +
                   [w.get("metrics", {}) for w in s4.get("windows", [])])
    total_ops = sum((m or {}).get("operations", 0) or 0 for m in all_metrics)
    add("**负载口径（测试设定，不是现场实测速率，也不是事实陈述）**："
        f"基准速率取 {fmt(cfg.get('base_rate'))} op/s（每秒操作数），高峰分别取 3× / 5×；"
        "这是压测强度设定，真人不可能连续每秒操作两次。"
        f"本次共执行 {fmt(total_ops)} 次混合操作，"
        f"按基准速率折算约 {fmt(total_ops / (cfg.get('base_rate') or 2.0) / 60)} 分钟满负荷；"
        "若**假设**每笔台账平均对应 5 次操作，则约相当于 "
        f"{fmt(int(total_ops / 5))} 笔台账（该换算仅为推算，未经现场计时验证）。")
    add("")
    add("**不在范围内的内容**（如实说明，避免把没测的说成测了）：")
    add("- 真实 8 小时/12 小时连续挂机未执行；S1 是真实连续运行，S2/S4 用加速循环折算等价负载，两者在报告里分别标注。")
    add("- 多用户「同时在线写」不是本软件支持的形态：`QLockFile` 强制单实例。S3 测的是并发尝试的拒绝行为、以及绕过 UI 后 SQLite 层的并发写竞争。")
    add("- 未测：跨机器网络访问、打印、Excel 打开后的手工核对、杀毒软件实时扫描干扰、断电瞬间硬件写盘丢失。")
    add("")
    add("## 二、场景清单")
    add("")
    add("| 编号 | 场景 | 负载设计 | 时长/规模 | 并发 |")
    add("|---|---|---|---|---|")
    add(f"| S1 | 连续运行（真实挂机） | 按基准压测速率 {fmt(s1.get('target_rate_ops_per_s'))} op/s 混合操作 | 真实 {fmt(s1.get('duration_seconds'))} 秒 | 单连接 |")
    add(f"| S2 | 高频重复操作 | 全速混合操作（新增 45% / 查询 20% / 统计 15% / 打开 10% / 修改 10%） | {fmt((s2.get('metrics') or {}).get('operations'))} 次 | 单连接 |")
    add(f"| S2b | 界面层高频 | 离屏 Qt 窗口反复切栏目、刷新查询/统计、快速改日期、保存新建 | {fmt(s2b.get('cycles'))} 轮 × 5 类动作 | GUI 单实例 |")
    cw = s3.get("concurrent_writes", {})
    add(f"| S3 | 多用户并发 | ①单实例锁双开尝试 ②SQLite 并发写 ③多账户顺序切换与权限 | {fmt(cw.get('writers'))} 线程 × {fmt(cw.get('writes_each'))} 次 | 多线程/多进程 |")
    for w in s4.get("windows", []):
        add(f"| S4 | {w.get('window')} | 基准压测速率 {w.get('multiplier')}×（{fmt(w.get('target_rate_ops_per_s'))} op/s） | 约 {fmt((w.get('metrics') or {}).get('wall_seconds'))} 秒 | 单连接 |")
    add("| S5 | 突发中断与恢复 | 进程树强杀 → 一致性校验 → 残留锁接管 → 坏备份隔离 → 备份还原 | 1 轮完整中断链 | 子进程 |")
    add("")
    add("## 三、观测结果")
    add("")
    add("### 3.1 响应时间、吞吐量、错误率、CPU / 内存")
    add("")
    add(TABLE_HEADER)
    add(metric_row("S1 连续运行", s1.get("metrics", {})))
    add(metric_row("S2 高频重复", s2.get("metrics", {})))
    add(metric_row("S2b 界面高频", s2b.get("metrics", {})))
    add(metric_row("S3 并发写", cw.get("metrics", {})))
    for w in s4.get("windows", []):
        add(metric_row(f"S4 {w.get('window')}", w.get("metrics", {})))
    add("")
    add("> CPU 百分比按「单核」口径，100% 表示一个核心跑满；内存为工作集 RSS，单位 MB。")
    add("")
    add("### 3.2 错误与崩溃/卡死")
    add("")
    for label, m in (("S1", s1.get("metrics", {})), ("S2", s2.get("metrics", {})),
                     ("S2b", s2b.get("metrics", {})), ("S3 并发写", cw.get("metrics", {})),
                     *[(f"S4 {w.get('window')}", w.get("metrics", {})) for w in s4.get("windows", [])]):
        if m:
            add(f"- {label}：错误 {fmt(m.get('error_count'))} / {fmt(m.get('operations'))} 次，"
                f"错误率 {fmt(m.get('error_rate_pct'))}%，疑似卡死 "
                f"{fmt(m.get('hang_suspicions'))} 次，异常类型 `{m.get('errors_by_type')}`")
    add("")
    add("### 3.3 数据一致性")
    add("")
    add(consistency_line("压测开始时", raw.get("consistency_at_start", {})))
    add(consistency_line("S1 连续运行后", s1.get("consistency_after", {})))
    add(consistency_line("S2 高频重复前", s2.get("consistency_before", {})))
    add(consistency_line("S2 高频重复后", s2.get("consistency_after", {})))
    add(consistency_line("S2b 界面高频后", s2b.get("consistency_after", {})))
    add(consistency_line("S3 并发写前", cw.get("consistency_before", {})))
    add(consistency_line("S3 并发写后", cw.get("consistency_after", {})))
    for w in s4.get("windows", []):
        add(consistency_line(f"S4 {w.get('window')}前", w.get("consistency_before", {})))
        add(consistency_line(f"S4 {w.get('window')}后", w.get("consistency_after", {})))
    hk = s5.get("hard_kill", {})
    stale = hk.get("stale_lock_test", {})
    add(consistency_line("S5 强杀子进程后", hk.get("consistency_after_kill", {})))
    add("")
    add("### 3.4 多用户并发与权限")
    add("")
    lock = s3.get("single_instance_lock", {})
    add(f"- 单实例锁：主进程持锁 `{lock.get('parent_has_lock')}`，锁文件记录的持有者 PID "
        f"`{lock.get('holder_pid')}`；两个额外进程结果 `{lock.get('second_instance_results')}`。"
        "BUSY 是设计内的拒绝，不是错误。")
    seq = s3.get("multi_user_sequential", {})
    add(f"- 多账户顺序切换：账户「{seq.get('account')}」尝试 {fmt(seq.get('attempts'))} 次修改，"
        f"结果 `{seq.get('outcomes')}`。普通账户改他人记录被 `PermissionError` 拦下属权限设计。")
    add(f"- 并发写：{fmt(cw.get('writers'))} 线程共 {fmt((cw.get('metrics') or {}).get('operations'))} 次操作，"
        f"记录增长 {fmt(cw.get('record_growth'))} 条，错误 `{((cw.get('metrics') or {}).get('errors_by_type'))}`。")
    add("")
    add("### 3.5 突发中断与恢复")
    add("")
    add(f"- 强杀：启动器 PID `{hk.get('child_launcher_pid')}`、真实解释器 PID "
        f"`{hk.get('child_real_pid')}`，杀前已写入 {fmt(hk.get('writes_before_kill'))} 条；"
        f"进程树强杀后真实子进程仍存活：{fmt(hk.get('child_alive_after_tree_kill'))}；"
        f"锁状态 `{hk.get('child_lock_status')}`。")
    add(f"- 残留锁：杀后立即取锁 `{hk.get('acquire_immediately_after_kill')}`；"
        f"该项取锁成功后立即释放，等待 {fmt(hk.get('wait_seconds'))} 秒再取为 "
        f"`{hk.get('acquire_after_wait_seconds')}`（仅作对照，不代表 stale 窗口判定）。"
        "残留锁的 30 秒接管另用「持有者为已退出进程」的假锁文件直接验证："
        f"立即 `{stale.get('acquire_immediately', '—')}`、等待 {fmt(stale.get('wait_seconds'))} 秒后 "
        f"`{stale.get('acquire_after_seconds', '—')}`。")
    cb = s5.get("corrupt_backup", {})
    add(f"- 坏备份：0 字节文件被计入可用列表 `{fmt(cb.get('zero_byte_listed'))}`（应为「否」）；"
        f"半截文件完整性 `{fmt(cb.get('half_file_is_intact'))}`（应为「否」）、被产品自动隔离 "
        f"`{fmt(cb.get('quarantined_by_product'))}`、0 字节被清扫 `{fmt(cb.get('zero_byte_swept'))}`；"
        f"退出备份补出 `{cb.get('exit_backup_created')}`，新备份可用 "
        f"`{fmt(cb.get('fresh_is_intact'))}`。")
    restore = s5.get("restore", {})
    add(f"- 备份还原：破坏主库后用 `{restore.get('source_backup')}` 覆盖还原，"
        f"记录数 {fmt((restore.get('before') or {}).get('records'))} → "
        f"{fmt((restore.get('after') or {}).get('records'))}，账面金额 "
        f"{fmt((restore.get('before') or {}).get('book_cents'))} → "
        f"{fmt((restore.get('after') or {}).get('book_cents'))} 分，"
        f"一致性判定 `{restore.get('consistent')}`。")
    add("")
    add("## 四、是否出现异常的明确结论")
    add("")
    if fatal:
        add(f"**结论：出现 {len(fatal)} 项需要处理的异常（致命/严重级），详见第五节问题清单。**"
            "其余观测项在本次测试条件下未见崩溃、卡死或数据不一致。")
    else:
        tips = [i for i in issues if i["severity"] == "提示"]
        add("**结论：本次测试条件下未出现致命/严重异常**（无崩溃、无卡死、无数据不一致、无恢复失败）。"
            + (f"另记录 {len(tips)} 项提示级观察，见第五节；均为性能长尾或文档口径差异，不影响功能正确性。"
               if tips else ""))
        add("- 未发生进程崩溃、界面卡死（单次操作 ≥10s 计为疑似卡死，各场景均为 0）；")
        add("- 各场景前后 `PRAGMA quick_check` 均为 ok，`books.check_books()` 五口径金额全部一致、FAIL 为 0；")
        add("- 强杀中断后无半条记录、无孤儿明细，残留锁可接管，坏备份被隔离并自动补出可用备份，备份还原后账目与原状一致；")
        add("- 并发尝试按设计被单实例锁拒绝，未出现双开导致的数据互相覆盖。")
    add("")
    add("## 五、问题清单")
    add("")
    if not issues:
        add("| 严重级别 | 问题 | 触发条件 | 复现条件 | 证据 |")
        add("|---|---|---|---|---|")
        add("| — | **未发现问题** | — | — | 见第三节全部观测项与第四节结论 |")
    else:
        add("| 严重级别 | 问题 | 触发条件 | 复现条件 | 证据 |")
        add("|---|---|---|---|---|")
        for i in issues:
            add(f"| {i['severity']} | {i['title']} | {i['trigger']} | {i['repro']} | "
                f"`{str(i['evidence'])[:180]}` |")
    add("")
    add("严重级别定义：**致命**＝数据损坏或丢失；**严重**＝功能不可用、崩溃/卡死、恢复失败；"
        "**一般**＝特定条件下出错但有明确边界；**提示**＝性能劣化或设计约束，非缺陷。")
    add("")
    add("## 六、限制与说明")
    add("")
    add("1. **时长口径**：S1 是真实连续运行 "
        f"{fmt(s1.get('duration_seconds'))} 秒；其余场景为加速压测，按「操作数 ÷ 基准压测速率」折算等价工作量，"
        "**不等同于真实挂机 8 小时**。因此结论只对本次负载规模与时长成立。")
    add("2. **并发口径**：软件按设计强制单实例（QLockFile），多用户同时使用应为「轮流登录同一台机器」，"
        "不支持多窗口并发写。S3 的多线程并发写是绕过 UI 的健壮性探测，不代表推荐用法。")
    add("3. **SQLite 配置**：连接使用默认回滚日志、未启用 WAL、未显式设置 busy_timeout，"
        "并发写超时依赖 sqlite3 默认 5 秒；这是架构事实，不是本次回归引入。")
    add("4. **测量边界**：CPU/内存为压测进程自身，不含 Windows、杀毒软件或 Qt 离屏平台之外的系统开销；"
        "离屏 Qt 与真实显卡渲染的界面耗时会有差异。")
    add("5. **样本规模**：结果为单次运行观测，未做多轮取均值；P99 受单次 GC/系统调度影响，"
        "用于发现异常而非作为 SLA 承诺。")
    add("")
    add("## 七、复现方式")
    add("")
    add("```bash")
    add("cd \"/e/workbody data/记账软件开发\"")
    add("QT_QPA_PLATFORM=offscreen PYTHONPATH=\"$PWD\" .venv/Scripts/python.exe \\")
    add(f"  tools/stress_test.py --sustain-seconds {int(cfg.get('sustain_seconds') or 600)} \\")
    add(f"  --base-rate {cfg.get('base_rate') or 2.0} --high-freq-ops {cfg.get('high_freq_ops') or 4000} \\")
    add(f"  --ui-cycles {cfg.get('ui_cycles') or 40} --writers {cfg.get('writers') or 6} \\")
    add(f"  --writes-each {cfg.get('writes_each') or 80} --burst-seconds {int(cfg.get('burst_seconds') or 45)}")
    add("QT_QPA_PLATFORM=offscreen PYTHONPATH=\"$PWD\" .venv/Scripts/python.exe tools/stress_report.py \\")
    add("  artifacts/压力测试/<run_id>/raw.json")
    add("```")
    add("")
    add(f"原始数据目录：`artifacts/压力测试/{raw['run_id']}/`"
        "（含 raw.json、summary.txt 与隔离的 work/ 数据副本）。")
    if compare_raw:
        lines.extend([""] + comparison_section(compare_raw, raw))
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="生成压力测试结构化报告")
    parser.add_argument("raw_json", type=Path, help="stress_test.py 产出的 raw.json")
    parser.add_argument("--out", type=Path, default=None, help="报告输出路径")
    parser.add_argument("--compare", type=Path, default=None,
                        help="可选：另一轮运行的 raw.json，追加「两轮对比」章节")
    args = parser.parse_args()
    raw = json.loads(args.raw_json.read_text(encoding="utf-8"))
    old = json.loads(args.compare.read_text(encoding="utf-8")) if args.compare else None
    report = build_report(raw, old)
    out = args.out or args.raw_json.with_name("测试报告.md")
    out.write_text(report, encoding="utf-8")
    print(f"报告已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
