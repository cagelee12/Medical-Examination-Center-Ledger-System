"""运行日志与全局异常兜底。

为什么需要这一层
----------------
打包后的程序是 ``console=False``：进程没有控制台，PySide6 的 traceback 无处可写。
一旦 UI 槽函数里有未捕获异常，用户看到的现象就是「窗口自己没了」，既不弹框、
也不留痕，现场只能描述成「它闪退了」——这种情况无法定位，也无法复现。

本模块做四件事，每一件都刻意做了失败隔离，**日志系统自身绝不允许把程序弄崩**：

1. 日志落盘：``%LOCALAPPDATA%\\体检中心台账\\logs\\app-YYYYMMDD.log``，
   单文件 2MB 轮转、最多保留 3 份，30 天前的日志启动时清理；
2. 接管 ``sys.excepthook`` 与 ``threading.excepthook``：异常先写盘，再弹一次说明框；
3. 接管 Qt 消息处理器：QSS 解析失败、布局警告这类 ``qWarning`` 以前完全看不到，
   现在一并进日志（限流，避免同一警告刷屏）；
4. ``faulthandler``：段错误这类 Python 层拦不住的崩溃，把 C 栈写进 ``fatal.log``。

测试与演练可通过 ``LEDGER_LOG_DIR`` 改目录，避免污染真实用户目录。
"""

from __future__ import annotations

import faulthandler
import logging
import os
import sys
import tempfile
import threading
from datetime import date, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_DIR_ENV = "LEDGER_LOG_DIR"
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3
KEEP_DAYS = 30

_logger = logging.getLogger("ledger")
_fatal_handle = None
_crash_dialog_open = False


def _write_fallback(message: str) -> None:
    """日志落盘失败时的最后一条退路。

    打包后 ``sys.stderr`` 是 None，``print`` 等于扔进黑洞。于是"程序起不来"
    在现场表现为：没有窗口、没有日志、什么都查不到。这里往系统临时目录补一行，
    至少能回答"它到底走到哪一步了"。本身失败也不允许影响启动。
    """
    try:
        fallback = Path(tempfile.gettempdir()) / "体检中心台账-启动错误.log"
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with fallback.open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {message}\n")
    except OSError:
        pass


def log_directory() -> Path:
    """日志目录：默认在用户本地数据目录下，可用环境变量覆盖（测试/演练用）。"""
    override = os.environ.get(LOG_DIR_ENV)
    if override:
        return Path(override)
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return root / "体检中心台账" / "logs"


def current_log_file() -> Path:
    """当天日志文件路径（``setup_logging`` 之前调用也能算出位置，供提示文案使用）。"""
    return log_directory() / f"app-{date.today():%Y%m%d}.log"


def setup_logging(version: str = "", level: int = logging.INFO) -> Path:
    """初始化日志：目录、轮转文件、可选控制台输出。

    Args:
        version: 写进首行日志的版本号，便于把「用户报的版本」与日志对上。
        level: 根日志级别，默认 INFO。

    Returns:
        当天日志文件路径；即使创建失败也返回预期路径，不抛异常。

    Raises:
        无。日志初始化失败只会退化为「无日志」，不影响程序启动。
    """
    target = current_log_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            target, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-7s [%(name)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        ))
        root = logging.getLogger()
        # 重复调用（测试、二次初始化）时先摘掉旧 handler，避免同一条日志写两遍
        for old in list(root.handlers):
            if isinstance(old, RotatingFileHandler):
                root.removeHandler(old)
                old.close()
        root.addHandler(handler)
        root.setLevel(level)
        # 源码运行时保留控制台输出；打包后 sys.stderr 为 None，跳过
        if sys.stderr is not None and not any(
            isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler)
            for h in root.handlers
        ):
            stream = logging.StreamHandler()
            stream.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
            root.addHandler(stream)
    except OSError as exc:  # 目录只读、磁盘满、权限不足
        message = f"[日志不可用] {exc}"
        print(message, file=sys.stderr or sys.__stdout__)
        _write_fallback(f"{message}（预期日志 {target}）")
        return target

    _purge_old_logs()
    _enable_faulthandler()
    _logger.info("=" * 64)
    _logger.info("启动 v%s | Python %s | %s", version or "?", sys.version.split()[0], sys.platform)
    _logger.info("日志文件 %s", target)
    return target


def _purge_old_logs() -> None:
    """删除 KEEP_DAYS 天前的日志；只删本模块命名的文件，绝不碰目录里的其他东西。"""
    cutoff = date.today() - timedelta(days=KEEP_DAYS)
    try:
        for path in log_directory().glob("app-*.log*"):
            stem = path.name.split("-", 1)[-1].split(".")[0]
            try:
                if datetime.strptime(stem, "%Y%m%d").date() < cutoff:
                    path.unlink(missing_ok=True)
            except ValueError:
                continue  # 不是日期命名的文件，不动
    except OSError:
        pass  # 清理失败不影响运行


def _enable_faulthandler() -> None:
    """把段错误/栈溢出这类硬崩溃的 C 栈写进 fatal.log。"""
    global _fatal_handle
    if _fatal_handle is not None:
        return
    try:
        fatal = log_directory() / "fatal.log"
        _fatal_handle = open(fatal, "a", encoding="utf-8", errors="replace")
        faulthandler.enable(file=_fatal_handle, all_threads=True)
    except (OSError, ValueError):
        _fatal_handle = None


# ---------------------------------------------------------------- 异常钩子

def install_excepthook() -> None:
    """接管主线程与子线程的未捕获异常。可重复调用。"""
    sys.excepthook = _excepthook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_excepthook


def _excepthook(exc_type, exc_value, exc_tb) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return
    _logger.critical("主线程未捕获异常", exc_info=(exc_type, exc_value, exc_tb))
    _notify_crash(exc_type, exc_value)


def _thread_excepthook(args) -> None:
    if args.exc_type is SystemExit:
        return
    _logger.critical(
        "子线程 %s 未捕获异常",
        getattr(args.thread, "name", "?"),
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


def _notify_crash(exc_type, exc_value) -> None:
    """弹一次说明框。任何一步失败都静默——此时已经在处理崩溃，不能再崩一次。

    离屏（``offscreen``/``minimal``）与显式关闭（``LEDGER_NO_CRASH_DIALOG=1``）
    时不弹框：模态框在无窗口环境里会永久阻塞事件循环，把自动化测试和无头演练卡死。
    """
    global _crash_dialog_open
    if _crash_dialog_open or os.environ.get("LEDGER_NO_CRASH_DIALOG"):
        return
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance()
        if app is None:
            return  # 命令行/测试环境：只写日志
        if app.platformName() in ("offscreen", "minimal"):
            return
        # 跑 unittest 时一律不弹：模态框会把测试进程永久挂住，
        # 而"异常被写进日志"这个可验证的事实已经成立，不需要人点确定。
        if "unittest" in sys.modules:
            return
        _crash_dialog_open = True
        detail = f"{exc_type.__name__}: {exc_value}"
        if len(detail) > 300:
            detail = detail[:300] + "…"
        box = QMessageBox()
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle("程序遇到问题")
        box.setText("刚才的操作出现了异常，已经记录到日志文件。")
        box.setInformativeText(
            f"{detail}\n\n"
            f"日志：{current_log_file()}\n\n"
            "已保存的数据不会丢失。如果反复出现，请把最新的日志文件发给维护人员。"
        )
        box.setStandardButtons(QMessageBox.Ok)
        box.exec()
    except Exception:  # noqa: BLE001 - 崩溃处理路径必须吞掉一切
        pass
    finally:
        _crash_dialog_open = False


def install_qt_message_handler() -> None:
    """把 Qt 自身的警告（QSS 解析失败、布局异常）导进日志。

    Qt 的警告可能每秒刷几十条，这里做简单限流：同一条消息只记前 5 次。
    """
    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    except ImportError:
        return

    counts: dict[str, int] = {}
    levels = {
        QtMsgType.QtDebugMsg: logging.DEBUG,
        QtMsgType.QtInfoMsg: logging.INFO,
        QtMsgType.QtWarningMsg: logging.WARNING,
        QtMsgType.QtCriticalMsg: logging.ERROR,
        QtMsgType.QtFatalMsg: logging.CRITICAL,
    }

    def handler(mode, context, message):
        key = message[:80]
        counts[key] = counts.get(key, 0) + 1
        if counts[key] <= 5:
            _logger.log(levels.get(mode, logging.INFO), "Qt: %s", message.strip())
        elif counts[key] == 6:
            _logger.warning("Qt: 同类消息过多，后续不再记录（%s…）", key)

    qInstallMessageHandler(handler)


def log_event(message: str, *args) -> None:
    """业务侧记录关键节点的便捷入口（登录、备份、导出等）。"""
    _logger.info(message, *args)


def log_warning(message: str, *args) -> None:
    """记录"功能降级但仍能跑"的问题（例如界面翻译没加载上）。

    用 WARNING 级而不是 INFO：这类问题不会让程序崩，但会让用户看到不该出现的
    英文按钮。日志按级别筛的时候必须跳出来，否则只能靠猜。
    """
    _logger.warning(message, *args)


def shutdown() -> None:
    """释放日志资源（faulthandler 会一直持有文件句柄）。

    正常退出时进程结束自会释放；测试与演练里临时目录需要能删掉，所以显式提供。
    """
    global _fatal_handle
    try:
        faulthandler.disable()
    except Exception:  # noqa: BLE001
        pass
    if _fatal_handle is not None:
        try:
            _fatal_handle.close()
        except OSError:
            pass
        _fatal_handle = None
