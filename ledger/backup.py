"""数据库自动备份。

为什么这样设计
--------------
用户的实际使用形态是「一台前台机、每天开一次、整天连续录入」。按天备份能防住
「某天机器坏了」，但防不住「上午录了 40 条，下午误删了一整条台账」——那份按天
备份里根本没有上午的数据。所以这里采用**两个时点**：

* 启动时：若今天还没有备份，先快照一份（保证「昨天之前的数据」至少有备份）；
* 退出时：如果数据库在最后一次备份之后又被改过，再补一份（把当天的工作也覆盖）。

两次都用 SQLite 官方的在线备份接口（``Connection.backup``），不是文件复制，
因此在 WAL/journal 存在时也能拿到一致快照。写完后立刻 ``PRAGMA quick_check``
校验，坏备份不留在目录里冒充好备份。

**半截文件是这里最危险的失败形态**：``sqlite3.connect(target)`` 会先建出空文件，
如果 ``source.backup()`` 中途失败（磁盘满、被占用、断电），文件会留在原地，而它
名字合法、时间最新。一旦被当成"今天已经备份过"，启动与退出就会双双跳过，当天
等于完全没有备份。所以这里做两层防护：

* 失败即清理：任何异常路径都删掉刚建出的文件；
* 使用前校验：判断"有没有可用备份"时用只读方式 ``quick_check``，不只看文件名，
  校验不过的改名成 ``.bad`` 留档，不再参与判定。

保留策略：按文件名倒序保留最近 ``KEEP`` 份（默认 30），更老的自动删除。
只删本模块命名规则（``ledger-YYYYMMDD-HHMMSS.db``）的文件，用户自己放进来的
文件一份都不碰。

所有失败都只记日志、不抛异常——备份坏了可以修，程序起不来就全完了。
"""

from __future__ import annotations

import os
import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Optional

from . import diagnostics

BACKUP_DIR_ENV = "LEDGER_BACKUP_DIR"
KEEP = 30
PREFIX = "ledger-"
_NAME_RE = re.compile(r"^ledger-(\d{8})-(\d{6})(?:-\d+)?\.db$")


def backup_directory(db_path) -> Path:
    """备份目录：默认与数据库同级的 ``backups``，可用环境变量覆盖（测试/演练用）。"""
    override = os.environ.get(BACKUP_DIR_ENV)
    if override:
        return Path(override)
    return Path(db_path).parent / "backups"


def _size_of(path) -> int:
    """文件大小；读不到按 0 处理（0 字节的备份一律视为无效）。"""
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0


def list_backups(db_path) -> list[Path]:
    """按时间倒序列出本模块产生的备份（新→旧）。

    0 字节文件直接排除：``sqlite3.connect`` 会先建空文件再写数据，写盘中断时就会
    留下这种文件。它名字合法、时间最新，但里面什么都没有——不能算备份。
    """
    folder = backup_directory(db_path)
    if not folder.is_dir():
        return []
    items = [
        p for p in folder.iterdir()
        if p.is_file() and _NAME_RE.match(p.name) and _size_of(p) > 0
    ]
    return sorted(items, key=lambda p: p.name, reverse=True)


def latest_backup(db_path) -> Optional[Path]:
    items = list_backups(db_path)
    return items[0] if items else None


def is_intact(path) -> bool:
    """备份是否真的能打开、结构是否完整。

    只看文件名和大小不够：进程被强杀、磁盘写满时，文件可能非 0 但内容残缺。
    这里用只读方式打开并跑 ``quick_check``，几毫秒的事，却能挡住"拿坏文件当备份"。
    """
    target = Path(path)
    if _size_of(target) <= 0:
        return False
    try:
        conn = sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            return _quick_check(conn) == "ok"
        finally:
            conn.close()
    except (OSError, sqlite3.Error, ValueError):
        return False


def _discard(path) -> None:
    """删除半截文件。清理本身失败只能记日志——此处已在处理失败，不能再抛。"""
    if path is None:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as exc:
        diagnostics.log_event("清理半截备份失败 %s：%s", path, exc)


def _quarantine(path) -> None:
    """把不可用的备份改名留档（后缀 .bad），让它不再参与"最新备份"的判定。"""
    try:
        bad = Path(str(path) + ".bad")
        if bad.exists():
            bad.unlink(missing_ok=True)
        Path(path).rename(bad)
        diagnostics.log_event("备份不可用，已改名留档 %s", bad.name)
    except OSError as exc:
        diagnostics.log_event("坏备份改名失败 %s：%s", path, exc)


def has_backup_for(db_path, day: Optional[date] = None) -> bool:
    """当天是否已经有一份**可用**的备份。

    注意不能只看文件名：半截文件同样匹配日期，一旦被当成"今天备份过了"，
    启动与退出就会双双跳过，当天等于完全没有备份。
    """
    stamp = (day or date.today()).strftime("%Y%m%d")
    for path in list_backups(db_path):
        if _NAME_RE.match(path.name).group(1) != stamp:
            continue
        if is_intact(path):
            return True
        diagnostics.log_event("当日备份不可用（%s），稍后会重新备份", path.name)
        _quarantine(path)
    return False


def _quick_check(conn) -> str:
    """校验副本完整性。抽成独立函数是为了让"坏备份"这条分支可被测试注入。"""
    try:
        row = conn.execute("PRAGMA quick_check").fetchone()
        return row[0] if row else "empty"
    except sqlite3.Error as exc:
        return f"error: {exc}"


def _sweep_empty(folder: Path) -> None:
    """清掉历史遗留的 0 字节备份（上次写盘中断留下的），它们算不上备份。"""
    try:
        for path in folder.glob(f"{PREFIX}*.db"):
            if _size_of(path) == 0:
                diagnostics.log_event("清理历史空备份 %s", path.name)
                _discard(path)
    except OSError:
        pass


def create_backup(db_path, tag: str = "") -> Optional[Path]:
    """立即做一份备份并校验；成功返回路径，失败返回 None（只写日志）。"""
    source_path = Path(db_path)
    if not source_path.is_file() or source_path.stat().st_size == 0:
        diagnostics.log_event("自动备份跳过：数据库尚不存在或为空 %s", source_path)
        return None

    folder = backup_directory(db_path)
    target = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _sweep_empty(folder)
        from datetime import datetime
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = folder / f"{PREFIX}{stamp}.db"
        suffix = 1
        while target.exists():  # 同一秒内连续两次备份
            target = folder / f"{PREFIX}{stamp}-{suffix}.db"
            suffix += 1

        source = sqlite3.connect(str(source_path))
        try:
            dest = sqlite3.connect(str(target))
            try:
                source.backup(dest)
                ok = _quick_check(dest)
            finally:
                dest.close()
        finally:
            source.close()

        if ok != "ok":
            _discard(target)
            diagnostics.log_event("自动备份失败：quick_check=%s，已删除坏备份", ok)
            return None

        size_kb = target.stat().st_size / 1024
        diagnostics.log_event("自动备份完成 %s（%.0f KB）%s", target.name, size_kb, tag)
        prune_backups(db_path)
        return target
    except (OSError, sqlite3.Error) as exc:
        # 关键：写盘中途失败时 sqlite3 已经建了文件，不删就会留下半截文件；
        # 它名字合法、时间最新，会把当天的备份全部顶掉。
        _discard(target)
        diagnostics.log_event("自动备份失败：%s", exc)
        return None


def prune_backups(db_path, keep: int = KEEP) -> int:
    """只保留最近 ``keep`` 份，返回删除数量。"""
    items = list_backups(db_path)
    removed = 0
    for path in items[keep:]:
        try:
            path.unlink()
            removed += 1
        except OSError as exc:
            diagnostics.log_event("清理旧备份失败 %s：%s", path.name, exc)
    if removed:
        diagnostics.log_event("清理旧备份 %d 份，保留最近 %d 份", removed, keep)
    return removed


def startup_backup(db_path) -> Optional[Path]:
    """启动时调用：今天没备份过才做。"""
    if has_backup_for(db_path):
        return None
    return create_backup(db_path, tag="（启动）")


def exit_backup(db_path) -> Optional[Path]:
    """退出时调用：数据库比最近一次备份新，才补一份。

    若最近那份备份其实打不开（写盘中断、被强杀），就不能拿它当"已经备份过"，
    否则当天最后一份备份也不会生成。
    """
    source_path = Path(db_path)
    if not source_path.is_file():
        return None
    newest = latest_backup(db_path)
    if newest is not None and not is_intact(newest):
        _quarantine(newest)
        newest = None
    if newest is not None:
        try:
            if source_path.stat().st_mtime <= newest.stat().st_mtime:
                return None  # 本次没有写入，不产生重复备份
        except OSError:
            pass  # 读不到时间就老老实实备一份
    return create_backup(db_path, tag="（退出前）")
