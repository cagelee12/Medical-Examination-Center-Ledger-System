"""单实例锁：同一台机器同时只允许一个记账进程。

为什么必须有
------------
业务层的保存是「读当前记录 → 合并 → 写回」的读-改-写流程（见 ``update_record``
与 ``append_record_items``）。两个进程同时写同一个 SQLite 时，数据库本身不会
损坏（SQLite 有文件锁），但两份内存状态会互相覆盖：A 窗口删掉一行、B 窗口仍
持有旧快照并保存，那一行就"复活"了。用户看到的现象是"删了又回来了"。

这类问题排查成本极高，而预防只要一个锁文件。使用 Qt 的 ``QLockFile``：
进程异常退出留下的锁会在 ``stale_ms`` 后被判定为失效并自动接管，不需要人工删。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QLockFile

LOCK_DIR_ENV = "LEDGER_LOCK_DIR"
SKIP_ENV = "LEDGER_SKIP_SINGLE_INSTANCE"
STALE_MS = 30_000


def lock_path() -> Path:
    """锁文件位置：默认与数据库同级的用户数据目录，可用环境变量覆盖。"""
    override = os.environ.get(LOCK_DIR_ENV)
    if override:
        return Path(override) / "app.lock"
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return root / "体检中心台账" / "app.lock"


def acquire(path: Optional[Path] = None, wait_ms: int = 0) -> Optional[QLockFile]:
    """尝试加锁。

    Args:
        path: 锁文件路径，默认 :func:`lock_path`。
        wait_ms: 等待毫秒数；0 表示立即返回（第二个实例无需等待）。

    Returns:
        成功返回持有中的 ``QLockFile``（**调用方必须保持引用**，对象被回收即解锁）；
        已有实例在运行时返回 ``None``。设置 ``LEDGER_SKIP_SINGLE_INSTANCE=1``
        时直接返回空锁对象，用于自动化演练。
    """
    if os.environ.get(SKIP_ENV):
        return QLockFile(str(Path(path or lock_path()).with_suffix(".skip")))
    target = Path(path or lock_path())
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return QLockFile(str(target))  # 建不了目录就退化：不阻塞启动
    lock = QLockFile(str(target))
    lock.setStaleLockTime(STALE_MS)
    if lock.tryLock(wait_ms):
        return lock
    return None


def holder_pid(path: Optional[Path] = None) -> Optional[int]:
    """读取锁持有者的 PID，仅用于提示文案与日志（拿不到就返回 None）。

    不直接用 ``QLockFile.getLockInfo()``：那个接口要先在本进程尝试过加锁
    才会填充内部状态，对"别人持有的锁"新建一个对象去问，只会得到 False。
    QLockFile 的锁文件首行就是持有者 PID，直接读更可靠。
    """
    target = Path(path or lock_path())
    try:
        first_line = target.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        return int(first_line.strip())
    except (OSError, ValueError, IndexError):
        return None
