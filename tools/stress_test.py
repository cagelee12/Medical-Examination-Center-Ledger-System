# -*- coding: utf-8 -*-
"""体检中心台账 · 每日高强度使用模拟压测（隔离环境，绝不触碰生产库）。

设计原则
--------
1. **只读生产、只写副本**：所有库、备份、锁、日志都放在 artifacts/压力测试/<run_id>/
   下，且用环境变量把子进程也圈在同一个目录里。
2. **架构边界如实呈现**：本软件是单机 PySide6 + SQLite 桌面程序，用 QLockFile 强制
   单实例，不提供多用户同时写。因此「多用户并发」拆成两类可验证实验：
   单实例锁的拒绝行为、以及绕过 UI 后 SQLite 层的并发写竞争。
3. **不伪造时间**：连续运行既能真实挂机（--sustain-seconds），也能用加速循环
   折算等价日负载；报告里必须写清哪一段是真实时长、哪一段是等价折算。
4. **一致性用产品自己的尺子**：books.check_books() 的五口径自检 + PRAGMA quick_check，
   每个场景前后各一次，避免"跑得快但账错了"。

运行
----
    # 冒烟（约 1 分钟，验证脚本本身没问题）
    QT_QPA_PLATFORM=offscreen python tools/stress_test.py --quick

    # 完整（默认真实持续 600 秒 + 其余场景，约 15 分钟）
    QT_QPA_PLATFORM=offscreen python tools/stress_test.py --sustain-seconds 600

输出：artifacts/压力测试/<run_id>/raw.json 与同目录的 summary.txt
"""
from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import random
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from ctypes.wintypes import DWORD, FILETIME  # noqa: E402
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Optional
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ledger import backup, books, single_instance  # noqa: E402
from ledger.constants import CHANNELS  # noqa: E402
from ledger.database import Database  # noqa: E402
from ledger.seed import apply_account_seed  # noqa: E402

SEED_JSON = ROOT / "accounts_seed.json"
UNITS = ("郑州工业技师学院", "自来水公司", "保安公司", "顺丰72", "自选", "健康证食品80", "新宇公司健康证")
NAMES = ("张双彩", "王梦", "贺天福", "李刻勤", "张三", "李四", "王五", "陈国庆", "何静", "刘翔")
LINES = (
    {"code": "lab", "quantity": 1, "unit_price_cents": 11300, "refund_cents": 3390},
    {"code": "ultrasound", "quantity": 1, "unit_price_cents": 35100, "refund_cents": 3510},
    {"code": "general", "quantity": 2, "unit_price_cents": 0, "refund_cents": 0},
)
SLOW_THRESHOLD_MS = 10_000.0   # 单操作超过 10s 记为「疑似卡死」


# --------------------------------------------------------------------------- 资源采样

class _PMC(ctypes.Structure):
    """PROCESS_MEMORY_COUNTERS：只取工作集与峰值，避免引入 psutil 依赖。"""

    _fields_ = [
        ("cb", DWORD), ("PageFaultCount", DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _filetime_100ns(ft: FILETIME) -> int:
    """把 FILETIME 的高低 32 位合成 100ns 整数。"""
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


def process_snapshot() -> tuple[float, float]:
    """返回 (累计 CPU 秒, 工作集 MB)。Windows 用 kernel32/psapi，其余平台回退到 resource。"""
    if sys.platform != "win32":
        import resource
        usage = resource.getrusage(resource.RUSAGE_SELF)
        return usage.ru_utime + usage.ru_stime, usage.ru_maxrss / 1024 / 1024

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    # 64 位句柄必须显式声明返回类型，否则 ctypes 默认 c_int 会把 HANDLE 截断；
    # 截断后 GetProcessTimes / GetProcessMemoryInfo 会静默返回失败数据。
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.GetProcessTimes.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME),
    ]
    handle = kernel32.GetCurrentProcess()
    creation, exit_ft, kernel_ft, user_ft = FILETIME(), FILETIME(), FILETIME(), FILETIME()
    kernel32.GetProcessTimes(
        handle, ctypes.byref(creation), ctypes.byref(exit_ft),
        ctypes.byref(kernel_ft), ctypes.byref(user_ft))
    cpu = (_filetime_100ns(kernel_ft) + _filetime_100ns(user_ft)) / 1e7

    pmc = _PMC()
    pmc.cb = ctypes.sizeof(_PMC)
    psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PMC), DWORD]
    psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb)
    return cpu, pmc.WorkingSetSize / 1024 / 1024


class Sampler:
    """后台每 interval 秒采一次本进程 CPU 与内存；CPU% 按「单核百分比」计。"""

    def __init__(self, interval: float = 1.0) -> None:
        self.interval = interval
        self.samples: list[dict[str, float]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        prev_cpu, _ = process_snapshot()
        prev_t = time.perf_counter()
        while not self._stop.is_set():
            self._stop.wait(self.interval)
            if self._stop.is_set():
                break
            now_cpu, rss = process_snapshot()
            now_t = time.perf_counter()
            dt = now_t - prev_t
            self.samples.append({
                "t": round(now_t, 2),
                "cpu_pct_one_core": round((now_cpu - prev_cpu) / dt * 100, 2) if dt else 0.0,
                "rss_mb": round(rss, 2),
            })
            prev_cpu, prev_t = now_cpu, now_t

    def __enter__(self) -> "Sampler":
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self._stop.set()
        self._thread.join(timeout=3)

    def summary(self) -> dict[str, float]:
        """汇总 CPU 均值/峰值与内存起点/终点/峰值/增量。"""
        if not self.samples:
            return {}
        cpus = [s["cpu_pct_one_core"] for s in self.samples]
        rss = [s["rss_mb"] for s in self.samples]
        return {
            "samples": len(self.samples),
            "cpu_avg_pct_one_core": round(sum(cpus) / len(cpus), 2),
            "cpu_peak_pct_one_core": round(max(cpus), 2),
            "rss_start_mb": round(rss[0], 2),
            "rss_end_mb": round(rss[-1], 2),
            "rss_peak_mb": round(max(rss), 2),
            "rss_growth_mb": round(rss[-1] - rss[0], 2),
        }


# --------------------------------------------------------------------------- 指标

def _pct(values: list[float], q: float) -> float:
    """线性插值分位数，避免 statistics.quantiles 在小样本上报错。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return round(ordered[lo], 3)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo), 3)


@dataclass
class Metrics:
    """单个场景的观测容器：延迟、错误、吞吐、资源、疑似卡死。"""

    name: str
    latencies_ms: list[float] = field(default_factory=list)
    errors: Counter = field(default_factory=Counter)
    error_samples: list[str] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    ops: int = 0
    wall_s: float = 0.0
    resources: dict[str, float] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def record(self, latency_ms: float, exc: Optional[BaseException] = None) -> None:
        """登记一次操作：异常按类型计数，超长操作算一次疑似卡死。

        多线程场景会并发调用，Counter 的 += 不是原子操作，必须加锁，
        否则错误率会被少统计。
        """
        with self._lock:
            self.ops += 1
            self.latencies_ms.append(round(latency_ms, 3))
            if latency_ms >= SLOW_THRESHOLD_MS:
                self.errors["疑似卡死(>10s)"] += 1
            if exc is not None:
                key = type(exc).__name__
                self.errors[key] += 1
                if len(self.error_samples) < 8:
                    self.error_samples.append(f"{key}: {str(exc)[:160]}")

    def summary(self) -> dict[str, Any]:
        """输出报告可直接引用的结构化数字。"""
        lat = self.latencies_ms
        err_n = sum(v for k, v in self.errors.items() if not k.startswith("疑似卡死"))
        return {
            "operations": self.ops,
            "wall_seconds": round(self.wall_s, 2),
            "throughput_ops_per_s": round(self.ops / self.wall_s, 2) if self.wall_s else 0.0,
            "latency_ms": {
                "p50": _pct(lat, 0.50), "p95": _pct(lat, 0.95),
                "p99": _pct(lat, 0.99), "max": round(max(lat), 3) if lat else 0.0,
            },
            "error_count": err_n,
            "error_rate_pct": round(err_n / self.ops * 100, 4) if self.ops else 0.0,
            "errors_by_type": dict(self.errors),
            "error_samples": self.error_samples,
            "hang_suspicions": self.errors.get("疑似卡死(>10s)", 0),
            "resources": self.resources,
            "extra": self.extra,
        }


# --------------------------------------------------------------------------- 数据准备与一致性

def make_line_set(rng: random.Random) -> list[dict[str, Any]]:
    """生成 2–3 行合法明细：金额均通过 money_guard 校验，不会人为制造错误数据。"""
    picked = rng.sample(list(LINES), k=rng.randint(2, 3))
    return [dict(line) for line in picked]


def make_record_args(rng: random.Random, day_offset: int) -> tuple[str, str, str, str, list[dict], str]:
    """构造一条台账参数，日期分布在今天前 30 天内。"""
    d = date.today() - timedelta(days=day_offset)
    return (
        d.isoformat(), rng.choice(CHANNELS), rng.choice(UNITS), rng.choice(NAMES),
        make_line_set(rng), rng.choice(NAMES),
    )


def seed_database(db_path: Path, records: int, rng: random.Random) -> dict[str, Any]:
    """建账户 + 铺底数据；返回铺底规模，便于报告说明数据基线。"""
    db = Database(db_path)
    user_n = apply_account_seed(db, SEED_JSON)
    t0 = time.perf_counter()
    for i in range(records):
        args = make_record_args(rng, i % 30)
        db.create_record(*args)
    return {
        "users": user_n, "baseline_records": records,
        "seed_seconds": round(time.perf_counter() - t0, 2),
        "db_size_mb": round(db_path.stat().st_size / 1024 / 1024, 2),
    }


def consistency(db_path: Path) -> dict[str, Any]:
    """用产品自带的五口径自检 + SQLite quick_check 判定数据一致性。"""
    db = Database(db_path)
    check = books.check_books(db)
    with db.session() as conn:
        quick = conn.execute("PRAGMA quick_check").fetchone()[0]
        n_records = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        n_items = conn.execute("SELECT COUNT(*) FROM record_items").fetchone()[0]
    return {
        "quick_check": quick,
        "books_ok": bool(check.ok),
        "fail_count": check.fail_count,
        "warn_count": check.warn_count,
        "findings": [f.code for f in check.findings][:10],
        "records": n_records,
        "items": n_items,
        "book_cents": check.book_cents,
        "detail_cents": check.detail_cents,
        "stats_cents": check.stats_cents,
        "item_sum_cents": check.item_sum_cents,
        "month_sum_cents": check.month_sum_cents,
    }


def mixed_operation(db: Database, rng: random.Random, idx: int, admin: dict) -> str:
    """按典型前台比例做一次操作：45% 新增 / 20% 查询 / 15% 统计 / 10% 打开 / 10% 修改。"""
    r = rng.random()
    if r < 0.45:
        db.create_record(*make_record_args(rng, idx % 30))
        return "create"
    if r < 0.65:
        db.list_records(keyword=rng.choice(("", "张", "王")), channel=rng.choice(("",) + CHANNELS))
        return "query"
    if r < 0.80:
        db.stats_totals()
        db.stats_by_item()
        return "stats"
    if r < 0.90:
        rows = db.list_records()
        if rows:
            db.get_record(rng.choice(rows)["id"])
        return "open"
    rows = db.list_records()
    if not rows:
        return "update_skipped"
    rec = db.get_record(rng.choice(rows)["id"])
    items = [{
        "id": line["id"], "code": line["item_code"], "quantity": line["quantity"],
        "unit_price_cents": line["unit_price_cents"], "refund_cents": line["refund_cents"],
    } for line in rec["items"]]
    db.update_record(rec["id"], rec["record_date"], rec["channel"], rec["unit"],
                     rec["name"] + "改", items, operator=admin["name"], actor=admin,
                     deleted_ids=[])
    return "update"


def run_workload(db_path: Path, *, name: str, rng: random.Random, ops: Optional[int] = None,
                 seconds: Optional[float] = None, rate: Optional[float] = None,
                 threads: int = 1) -> tuple[Metrics, dict[str, Any]]:
    """通用负载执行器：按操作次数或时长运行，可选限速（峰值速率）。

    Args:
        ops: 总操作数（与 seconds 二选一）。
        seconds: 持续时长（与 ops 二选一）。
        rate: 每秒目标操作数的上限；None 表示全速压测。
        threads: 并发线程数；每线程独立 Database 实例，模拟多个连接。
    """
    m = Metrics(name)
    admin = {"id": 1, "name": "李刻勤", "is_admin": True}
    dbs = [Database(db_path) for _ in range(threads)]
    t_start = time.perf_counter()
    with Sampler(0.5) as sampler:
        if threads == 1:
            _worker(dbs[0], rng, m, t_start, ops, seconds, rate, admin)
        else:
            barrier = threading.Barrier(threads)
            per_thread_ops = math.ceil(ops / threads) if ops else None
            jobs = [
                threading.Thread(target=_worker,
                                 args=(dbs[i], random.Random(rng.random() + i), m,
                                       t_start, per_thread_ops, seconds,
                                       rate / threads if rate else None, admin),
                                 kwargs={"barrier": barrier})
                for i in range(threads)
            ]
            for job in jobs:
                job.start()
            for job in jobs:
                job.join()
    m.wall_s = time.perf_counter() - t_start
    m.resources = sampler.summary()
    return m, consistency(db_path)


def _worker(db: Database, rng: random.Random, m: Metrics, t_start: float,
            ops: Optional[int], seconds: Optional[float], rate: Optional[float],
            admin: dict, barrier: Optional[threading.Barrier] = None) -> None:
    """单线程操作循环；异常一律记录不抛出，保证压测跑完整个窗口。"""
    if barrier:
        barrier.wait()
    n = 0
    while True:
        if ops is not None and n >= ops:
            break
        if seconds is not None and time.perf_counter() - t_start >= seconds:
            break
        if rate:
            target = t_start + (n + 1) / rate
            now = time.perf_counter()
            if target > now:
                time.sleep(min(target - now, 0.5))
        t0 = time.perf_counter()
        exc = None
        try:
            mixed_operation(db, rng, n, admin)
        except Exception as e:  # noqa: BLE001 - 压测要统计错误而不是中断
            exc = e
        m.record((time.perf_counter() - t0) * 1000, exc)
        n += 1


# --------------------------------------------------------------------------- 场景

def scenario_sustain(db_path: Path, seconds: float, rng: random.Random,
                     rate: float) -> dict[str, Any]:
    """S1 真实连续运行：按日常速率持续 N 秒，观测长时间内存/CPU 漂移。"""
    m, after = run_workload(db_path, name="S1 连续运行", rng=rng, seconds=seconds, rate=rate)
    return {
        "scenario": "S1 连续运行（真实挂机）",
        "duration_seconds": round(m.wall_s, 1),
        "target_rate_ops_per_s": rate,
        "metrics": m.summary(),
        "consistency_after": after,
    }


def scenario_high_frequency(db_path: Path, ops: int, rng: random.Random) -> dict[str, Any]:
    """S2 高频重复操作：全速执行大规模混合操作。"""
    before = consistency(db_path)
    m, after = run_workload(db_path, name="S2 高频重复", rng=rng, ops=ops)
    return {
        "scenario": "S2 高频重复操作（全速）",
        "metrics": m.summary(),
        "consistency_before": before,
        "consistency_after": after,
        "record_growth": after["records"] - before["records"],
    }


def scenario_ui_cycles(db_path: Path, cycles: int) -> dict[str, Any]:
    """S2b 界面层高频：离屏窗口反复切栏目、刷新表格、快速改日期、保存新建。"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QDate  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    import app as appmod  # noqa: PLC0415
    from ledger.main_window import MainWindow  # noqa: PLC0415

    qt = QApplication.instance() or QApplication([])
    qt.setStyle("Fusion")
    appmod.configure_font(qt)
    qt.setStyleSheet(appmod.STYLE)
    db = Database(db_path)
    admin = {"id": 1, "name": "李刻勤", "is_admin": True}
    win = MainWindow(db, admin)
    win.resize(1420, 900)
    m = Metrics("S2b 界面高频")
    t0 = time.perf_counter()
    with Sampler(0.5) as sampler:
        for i in range(cycles):
            for action in ("switch_pages", "refresh_query", "refresh_stats",
                           "rapid_dates", "save_new"):
                start = time.perf_counter()
                exc = None
                try:
                    if action == "switch_pages":
                        win.nav.setCurrentIndex(i % 6)
                        qt.processEvents()
                    elif action == "refresh_query":
                        win.refresh_records()
                    elif action == "refresh_stats":
                        win.refresh_stats()
                    elif action == "rapid_dates":
                        for delta in range(6):
                            win.query_start.setDate(QDate(2026, 11, 1 + delta))
                            win.stats_end.setDate(QDate(2026, 11, 5 + delta % 20))
                            qt.processEvents()
                    else:
                        win.new_record()
                        win.unit_edit.setText("郑州工业技师学院")
                        win.name_edit.setText(f"压测客户{i}")
                        win.entry_lines = [dict(LINES[0], name="化验")]
                        win.refresh_entry_table()
                        with mock.patch("ledger.main_window.info"):
                            win.manual_save_record()
                except Exception as e:  # noqa: BLE001
                    exc = e
                m.record((time.perf_counter() - start) * 1000, exc)
    m.wall_s = time.perf_counter() - t0
    m.resources = sampler.summary()
    win.close()
    return {
        "scenario": "S2b 界面层高频（离屏 Qt）",
        "cycles": cycles,
        "metrics": m.summary(),
        "consistency_after": consistency(db_path),
    }


def _pid_alive(pid: int) -> bool:
    """用 tasklist 过滤 PID 判断存活。

    不用 OpenProcess：Windows 上只要还残留进程句柄（例如 Popen 持有），
    对已退出 PID 的 OpenProcess 依然会成功，会把死进程误判成活着。
    tasklist 只列活进程，输出按 bytes 处理，避开 GBK 解码问题。
    """
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                         capture_output=True, timeout=15)
    return str(pid).encode("ascii") in out.stdout


def _child_env(work: Path) -> dict[str, str]:
    """子进程环境变量：库/备份/锁/日志全部指向隔离目录。"""
    env = os.environ.copy()
    env.update({
        "LEDGER_DB_PATH": str(work / "ledger.db"),
        "LEDGER_BACKUP_DIR": str(work / "backups"),
        "LEDGER_LOG_DIR": str(work / "logs"),
        "LEDGER_LOCK_DIR": str(work / "lock"),
        "LEDGER_NO_CRASH_DIALOG": "1",
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": str(ROOT),
    })
    env.pop("LEDGER_SKIP_SINGLE_INSTANCE", None)
    return env


def scenario_concurrency(db_path: Path, work: Path, writers: int,
                         writes_each: int, rng: random.Random) -> dict[str, Any]:
    """S3 多用户并发：单实例锁拒绝 + 绕过 UI 后的 SQLite 并发写竞争。"""
    result: dict[str, Any] = {"scenario": "S3 多用户并发访问"}

    # (a) 单实例锁：主进程持锁，子进程必须被明确拒绝
    lock = single_instance.acquire()
    child_code = (
        "import sys; sys.path.insert(0, r'{root}'); "
        "from ledger import single_instance; "
        "lock = single_instance.acquire(); "
        "print('LOCKED' if lock else 'BUSY', flush=True); "
        "import time; time.sleep(0.2)"
    ).format(root=str(ROOT))
    child_results = []
    for _ in range(2):
        p = subprocess.run([sys.executable, "-c", child_code], env=_child_env(work),
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
        child_results.append(p.stdout.strip() or f"NO_OUTPUT(rc={p.returncode})")
    holder = single_instance.holder_pid()
    result["single_instance_lock"] = {
        "parent_has_lock": lock is not None,
        "holder_pid": holder,
        "second_instance_results": child_results,
        "expected": "BUSY 表示被单实例锁正确拒绝（设计行为，不是故障）",
    }
    del lock  # 释放：QLockFile 对象被回收即解锁

    # (b) SQLite 层并发写：多线程各自建连接，统计锁冲突与最终数据一致性
    before = consistency(db_path)
    m, after = run_workload(db_path, name="S3 并发写", rng=rng,
                            ops=writers * writes_each, threads=writers)
    result["concurrent_writes"] = {
        "writers": writers, "writes_each": writes_each,
        "metrics": m.summary(),
        "consistency_before": before,
        "consistency_after": after,
        "record_growth": after["records"] - before["records"],
    }

    # (c) 多账户顺序切换：普通账户改他人记录应被权限层拦下（预期错误）
    db = Database(db_path)
    normal = db.verify_user("张双彩", "1234") or {"id": 2, "name": "张双彩", "is_admin": False}
    rows = db.list_records()
    perm = Counter()
    for row in rows[:40]:
        try:
            rec = db.get_record(row["id"])
            items = [{
                "id": ln["id"], "code": ln["item_code"], "quantity": ln["quantity"],
                "unit_price_cents": ln["unit_price_cents"], "refund_cents": ln["refund_cents"],
            } for ln in rec["items"]]
            db.update_record(rec["id"], rec["record_date"], rec["channel"], rec["unit"],
                             rec["name"], items, operator=normal["name"], actor=normal,
                             deleted_ids=[])
            perm["允许修改"] += 1
        except Exception as e:  # noqa: BLE001
            perm[type(e).__name__] += 1
    result["multi_user_sequential"] = {
        "account": normal["name"],
        "attempts": min(40, len(rows)),
        "outcomes": dict(perm),
        "note": "普通账户改他人记录被拒绝属权限设计，不计为缺陷",
    }
    return result


def scenario_peaks(db_path: Path, rng: random.Random, base_rate: float,
                   burst_seconds: float) -> dict[str, Any]:
    """S4 早晚高峰：分别以 3×/5× 日常速率持续突发，观察延迟与错误率劣化。"""
    out = []
    for label, mult in (("早高峰", 3), ("晚高峰", 5)):
        rate = base_rate * mult
        ops = int(rate * burst_seconds)
        before = consistency(db_path)
        m, after = run_workload(db_path, name=f"S4 {label}", rng=rng,
                                ops=ops, rate=rate)
        out.append({
            "window": label, "multiplier": mult, "target_rate_ops_per_s": rate,
            "metrics": m.summary(),
            "consistency_before": before, "consistency_after": after,
        })
    return {"scenario": "S4 早晚高峰突发", "windows": out}


def scenario_recovery(db_path: Path, work: Path, rng: random.Random,
                      stale_wait: float = 33.0) -> dict[str, Any]:
    """S5 突发中断与恢复：强杀进程、残留锁接管、坏备份隔离、备份还原。"""
    result: dict[str, Any] = {"scenario": "S5 突发中断与恢复"}

    # (a) 子进程持锁并持续写入，主进程强杀它（等价断电/任务管理器结束进程）
    child_code = (
        "import sys, time, random; sys.path.insert(0, r'{root}'); "
        "from ledger import single_instance; "
        "from ledger.database import Database; "
        "lock = single_instance.acquire(); "
        "print('LOCK_STATUS=' + ('LOCKED' if lock else 'BUSY'), flush=True); "
        "print('HOLDER_PID=' + str(single_instance.holder_pid()), flush=True); "
        "print('CHILD_PID=' + str(__import__('os').getpid()), flush=True); "
        "db = Database(); "
        "print('READY', flush=True); "
        "i = 0\n"
        "while True:\n"
        "    db.create_record('2026-11-05', '单位刷卡', '压测单位', '中断测试' + str(i), "
        "[{{'code':'lab','quantity':1,'unit_price_cents':11300,'refund_cents':3390}}], "
        "operator='李刻勤'); i += 1; print('WROTE', i, flush=True)"
    ).format(root=str(ROOT))
    env = _child_env(work)
    proc = subprocess.Popen([sys.executable, "-u", "-c", child_code], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace")
    wrote_before_kill = 0
    child_lock = "UNKNOWN"
    child_holder = None
    child_real_pid: Optional[int] = None
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            line = proc.stdout.readline()  # type: ignore[union-attr]
            if not line:
                break
            line = line.strip()
            if line.startswith("LOCK_STATUS="):
                child_lock = line.split("=", 1)[1]
            elif line.startswith("HOLDER_PID="):
                child_holder = line.split("=", 1)[1]
            elif line.startswith("CHILD_PID="):
                child_real_pid = int(line.split("=", 1)[1])
            elif line.startswith("WROTE"):
                wrote_before_kill = int(line.split()[1])
                if wrote_before_kill >= 15:
                    break
    except Exception:  # noqa: BLE001 - 子进程输出异常也要继续杀进程
        pass
    # 本机 venv 的 python.exe 是启动器，会派生另一个 PID 的真正解释器；
    # 只 kill Popen.pid 会留下继续写库的子进程，必须按进程树强杀。
    if sys.platform == "win32":
        # taskkill 的中文提示是 GBK；显式指定编码，否则 subprocess 的读取线程
        # 会用 UTF-8 解码并在后台线程里抛 UnicodeDecodeError（脏日志）。
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       capture_output=True, timeout=20,
                       encoding="gbk", errors="replace")
    else:
        proc.kill()
    proc.wait(timeout=10)
    child_stderr = proc.stderr.read()[-600:] if proc.stderr else ""
    child_alive = _pid_alive(child_real_pid) if child_real_pid else None
    after_kill = consistency(db_path)
    dead_pid = single_instance.holder_pid()
    immediate = single_instance.acquire()
    immediate_ok = immediate is not None
    del immediate  # 立刻释放：后面 stale 测试不能被自己占着锁影响
    time.sleep(stale_wait)
    late = single_instance.acquire()
    late_ok = late is not None
    del late

    # 独立验证文档里的「30 秒 stale 自动接管」：造一个持有者是已退出进程、
    # 时间戳是「现在」的锁文件，30 秒内必须拒绝，过期后必须能接管。
    exited = subprocess.Popen([sys.executable, "-c", "import os; print(os.getpid(), flush=True)"],
                              env=env, stdout=subprocess.PIPE, text=True)
    dead_real_pid = int(exited.stdout.readline().strip())  # type: ignore[union-attr]
    exited.wait(timeout=10)
    lock_file = single_instance.lock_path()
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    import socket  # noqa: PLC0415
    dead_lock_text = f"{dead_real_pid}\n体检中心台账\n{socket.gethostname()}\n"
    lock_file.write_text(dead_lock_text, encoding="utf-8")
    stale_immediate = single_instance.acquire()
    stale_immediate_ok = stale_immediate is not None
    del stale_immediate
    # 若第一次就拿到了锁，Qt 会顺手删掉文件；重写一份，保证等待后的判定
    # 测的仍是同一把「刚写入的死进程锁」，而不是空目录。
    lock_file.write_text(dead_lock_text, encoding="utf-8")
    stale_wait_actual = 3.0 if stale_wait <= 5 else 31.0
    time.sleep(stale_wait_actual)
    stale_after = single_instance.acquire()
    stale_after_ok = stale_after is not None
    del stale_after

    result["hard_kill"] = {
        "child_launcher_pid": proc.pid,
        "child_real_pid": child_real_pid,
        "child_alive_after_tree_kill": child_alive,
        "child_lock_status": child_lock,
        "child_reported_holder_pid": child_holder,
        "writes_before_kill": wrote_before_kill,
        "child_stderr_tail": child_stderr,
        "consistency_after_kill": after_kill,
        "lock_holder_pid_after_kill": dead_pid,
        "acquire_immediately_after_kill": "LOCKED" if immediate_ok else "BUSY",
        "acquire_after_wait_seconds": "LOCKED" if late_ok else "BUSY",
        "wait_seconds": stale_wait,
        "stale_lock_test": {
            "fake_holder_pid": dead_real_pid,
            "fake_holder_alive": _pid_alive(dead_real_pid),
            "acquire_immediately": "LOCKED" if stale_immediate_ok else "BUSY",
            "acquire_after_seconds": "LOCKED" if stale_after_ok else "BUSY",
            "wait_seconds": stale_wait_actual,
            "expected": "30 秒内 BUSY、过期后 LOCKED（文档：异常退出后 30 秒自动接管）",
        },
    }

    # (b) 坏备份注入：0 字节与半截文件都不能顶掉当天备份
    good = backup.create_backup(db_path, tag="s5")
    folder = backup.backup_directory(db_path)
    zero = folder / "ledger-20990101-000000.db"
    zero.write_bytes(b"")
    half = folder / "ledger-20990102-000000.db"
    half.write_bytes(b"SQLite format 3\x00" + b"\x00" * 4096)
    listed = [p.name for p in backup.list_backups(db_path)]
    half_intact = backup.is_intact(half)
    has_backup = backup.has_backup_for(db_path)
    newest_before = backup.latest_backup(db_path)
    # 不手工隔离：让产品自己的 exit_backup() 发现最新备份已坏并补一份，
    # 这样验证的是真实恢复路径，而不是测试脚本替它做掉。
    fresh = backup.exit_backup(db_path)
    result["corrupt_backup"] = {
        "good_backup": good.name if good else None,
        "zero_byte_listed": zero.name in listed,
        "half_file_listed": half.name in listed,
        "half_file_is_intact": half_intact,
        "newest_before_exit_backup": newest_before.name if newest_before else None,
        "has_backup_for_before_exit": has_backup,
        "quarantined_by_product": (folder / (half.name + ".bad")).exists(),
        "zero_byte_swept": not zero.exists(),
        "exit_backup_created": fresh.name if fresh else None,
        "fresh_is_intact": backup.is_intact(fresh) if fresh else False,
    }

    # (c) 主库损坏后从备份还原：金额五口径必须完全对得上
    snap = consistency(db_path)
    restore_src = backup.create_backup(db_path, tag="restore")
    db_path.write_bytes(b"corrupted-by-stress-test" + b"\x00" * 1024)
    shutil.copy2(restore_src, db_path)
    restored = consistency(db_path)
    result["restore"] = {
        "source_backup": restore_src.name,
        "before": {"records": snap["records"], "book_cents": snap["book_cents"]},
        "after": {"records": restored["records"], "book_cents": restored["book_cents"]},
        "consistent": (restored["quick_check"] == "ok" and restored["books_ok"]
                       and restored["records"] == snap["records"]
                       and restored["book_cents"] == snap["book_cents"]),
        "restored_check": restored,
    }
    return result


# --------------------------------------------------------------------------- 主流程

def main() -> int:
    parser = argparse.ArgumentParser(description="体检中心台账高强度使用模拟压测")
    parser.add_argument("--quick", action="store_true", help="冒烟模式：缩短所有时长")
    parser.add_argument("--sustain-seconds", type=float, default=600.0,
                        help="S1 真实连续运行秒数（默认 600）")
    parser.add_argument("--base-rate", type=float, default=2.0,
                        help="日常速率（操作/秒），用于 S1 与 S4 折算")
    parser.add_argument("--high-freq-ops", type=int, default=4000, help="S2 操作次数")
    parser.add_argument("--ui-cycles", type=int, default=40, help="S2b 界面循环数")
    parser.add_argument("--writers", type=int, default=6, help="S3 并发写线程数")
    parser.add_argument("--writes-each", type=int, default=80, help="S3 每线程操作数")
    parser.add_argument("--burst-seconds", type=float, default=45.0, help="S4 每个高峰窗口秒数")
    parser.add_argument("--out", type=Path, default=None, help="输出目录")
    args = parser.parse_args()

    if args.quick:
        args.sustain_seconds = 20.0
        args.high_freq_ops = 200
        args.ui_cycles = 4
        args.writers = 3
        args.writes_each = 20
        args.burst_seconds = 5.0

    run_id = time.strftime("run-%Y%m%d-%H%M%S") + ("-quick" if args.quick else "")
    out = args.out or (ROOT / "artifacts" / "压力测试" / run_id)
    out.mkdir(parents=True, exist_ok=True)
    work = out / "work"
    work.mkdir(parents=True, exist_ok=True)
    db_path = work / "ledger.db"
    for key, value in (("LEDGER_DB_PATH", str(db_path)),
                       ("LEDGER_BACKUP_DIR", str(work / "backups")),
                       ("LEDGER_LOG_DIR", str(work / "logs")),
                       ("LEDGER_LOCK_DIR", str(work / "lock")),
                       ("LEDGER_NO_CRASH_DIALOG", "1")):
        os.environ[key] = value
    os.environ.pop("LEDGER_SKIP_SINGLE_INSTANCE", None)

    rng = random.Random(20261106)
    print(f"[压测] 运行目录 {out}", flush=True)
    baseline = seed_database(db_path, 800 if not args.quick else 120, rng)
    print(f"[压测] 铺底完成：{baseline}", flush=True)

    results: dict[str, Any] = {
        "run_id": run_id,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "app_version": "1.11.1",
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "config": vars(args),
        "isolation": {"database": str(db_path), "backups": str(work / "backups"),
                      "lock": str(work / "lock"), "logs": str(work / "logs")},
        "baseline": baseline,
        "consistency_at_start": consistency(db_path),
        "scenarios": {},
        "problems": [],
    }

    steps: list[tuple[str, Callable[[], dict[str, Any]]]] = [
        ("S1", lambda: scenario_sustain(db_path, args.sustain_seconds, rng, args.base_rate)),
        ("S2", lambda: scenario_high_frequency(db_path, args.high_freq_ops, rng)),
        ("S2b", lambda: scenario_ui_cycles(db_path, args.ui_cycles)),
        ("S3", lambda: scenario_concurrency(db_path, work, args.writers, args.writes_each, rng)),
        ("S4", lambda: scenario_peaks(db_path, rng, args.base_rate, args.burst_seconds)),
        ("S5", lambda: scenario_recovery(db_path, work, rng, 3.0 if args.quick else 33.0)),
    ]
    for key, fn in steps:
        print(f"[压测] 开始 {key} ...", flush=True)
        t0 = time.perf_counter()
        try:
            results["scenarios"][key] = fn()
            print(f"[压测] 完成 {key}（{time.perf_counter() - t0:.1f}s）", flush=True)
        except Exception as exc:  # noqa: BLE001 - 单个场景失败也要留下其余结果
            import traceback
            results["scenarios"][key] = {"error": f"{type(exc).__name__}: {exc}",
                                         "traceback": traceback.format_exc()[-2000:]}
            results["problems"].append({"scenario": key, "severity": "测试框架异常",
                                        "detail": str(exc)[:300]})
            print(f"[压测] {key} 异常：{exc}", flush=True)
        (out / "raw.json").write_text(json.dumps(results, ensure_ascii=False, indent=2),
                                      encoding="utf-8")

    raw = (out / "raw.json").read_text(encoding="utf-8")
    (out / "raw.json").write_text(raw, encoding="utf-8")
    summary_lines = [f"运行 {run_id}", f"基线 {baseline}"]
    for key, value in results["scenarios"].items():
        summary_lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)[:400]}")
    (out / "summary.txt").write_text("\n".join(summary_lines), encoding="utf-8")
    print(f"[压测] 结果已写入 {out / 'raw.json'}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
