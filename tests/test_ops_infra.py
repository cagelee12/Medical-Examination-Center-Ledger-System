# -*- coding: utf-8 -*-
"""运行日志、自动备份、单实例锁的回归测试。

这三块都属于"平时看不见、出事才救命"的基础设施，所以测试重点不是正常路径，
而是：失败时会不会把程序拖死、重复执行会不会产生重复/破坏、旧文件清理会不会误删。
"""
import logging
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger import backup, diagnostics, single_instance
from ledger.database import Database

ITEM = {"code": "doppler", "name": "多普勒", "quantity": 1,
        "unit_price_cents": 5000, "refund_cents": 1000}


def _close_log_handlers():
    """Windows 上文件句柄不释放就删不掉临时目录，测试结束必须显式关闭。"""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, RotatingFileHandler):
            root.removeHandler(handler)
            handler.close()
    diagnostics.shutdown()   # faulthandler 也持有 fatal.log 句柄


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name) / "logs"
        self.env = mock.patch.dict(os.environ, {diagnostics.LOG_DIR_ENV: str(self.dir)})
        self.env.start()

    def tearDown(self):
        _close_log_handlers()
        self.env.stop()
        self.temp.cleanup()

    def test_setup_creates_file_and_writes_version(self):
        target = diagnostics.setup_logging("9.9.9")
        self.assertEqual(target, diagnostics.current_log_file())
        self.assertTrue(target.is_file())
        text = target.read_text(encoding="utf-8")
        self.assertIn("启动 v9.9.9", text)

    def test_log_event_reaches_file(self):
        target = diagnostics.setup_logging("test")
        diagnostics.log_event("备份完成 %s", "x.db")
        self.assertIn("备份完成 x.db", target.read_text(encoding="utf-8"))

    def test_excepthook_records_traceback(self):
        target = diagnostics.setup_logging("test")
        diagnostics.install_excepthook()
        try:
            raise RuntimeError("异常必须被记录")
        except RuntimeError:
            sys.excepthook(*sys.exc_info())
        text = target.read_text(encoding="utf-8")
        self.assertIn("异常必须被记录", text)
        self.assertIn("Traceback", text)
        self.assertIn("CRITICAL", text)

    def test_excepthook_never_raises_even_without_qt(self):
        """崩溃处理路径本身不能再崩：没有 QApplication 时静默只写日志。"""
        diagnostics.setup_logging("test")
        diagnostics.install_excepthook()
        try:
            raise ValueError("无界面环境")
        except ValueError:
            sys.excepthook(*sys.exc_info())  # 不抛异常即通过

    def test_old_logs_are_purged_but_recent_kept(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        old = self.dir / f"app-{(date.today() - timedelta(days=90)):%Y%m%d}.log"
        recent = self.dir / f"app-{(date.today() - timedelta(days=3)):%Y%m%d}.log"
        foreign = self.dir / "用户自己的笔记.log"
        for path in (old, recent, foreign):
            path.write_text("x", encoding="utf-8")
        diagnostics.setup_logging("test")
        self.assertFalse(old.exists(), "30 天前的日志应被清理")
        self.assertTrue(recent.exists(), "近期日志必须保留")
        self.assertTrue(foreign.exists(), "非本模块命名的文件绝不能删")

    def test_repeated_setup_does_not_duplicate_lines(self):
        target = diagnostics.setup_logging("test")
        diagnostics.setup_logging("test")
        count = target.read_text(encoding="utf-8").count("启动 vtest")
        self.assertEqual(count, 2, "两次初始化应各写一行，而不是翻倍")


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.db_path = base / "data" / "ledger.db"
        self.backup_dir = base / "bk"
        self.env = mock.patch.dict(os.environ, {backup.BACKUP_DIR_ENV: str(self.backup_dir)})
        self.env.start()
        os.environ[diagnostics.LOG_DIR_ENV] = str(base / "logs")
        diagnostics.setup_logging("test")
        self.db = Database(self.db_path)
        self.db.create_record("2026-11-05", "单位刷卡", "测试单位", "张三", [ITEM], operator="张三")

    def tearDown(self):
        _close_log_handlers()
        self.env.stop()
        self.temp.cleanup()

    def test_backup_created_and_valid(self):
        path = backup.create_backup(self.db_path)
        self.assertIsNotNone(path)
        self.assertRegex(path.name, r"^ledger-\d{8}-\d{6}(-\d+)?\.db$")
        conn = sqlite3.connect(path)
        try:
            self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM records").fetchone()[0], 1,
                "备份必须包含数据，不是空壳")
        finally:
            conn.close()

    def test_startup_backup_is_once_per_day(self):
        first = backup.startup_backup(self.db_path)
        self.assertIsNotNone(first)
        self.assertTrue(backup.has_backup_for(self.db_path))
        self.assertIsNone(backup.startup_backup(self.db_path), "同一天不应重复备份")

    def test_exit_backup_skips_when_unchanged(self):
        backup.create_backup(self.db_path)
        self.assertIsNone(backup.exit_backup(self.db_path))

    def test_exit_backup_runs_when_db_changed(self):
        old = backup.create_backup(self.db_path)
        self.assertIsNotNone(old)
        # 模拟"本次开机后又录了一笔"：写入后 mtime 必然更新
        time.sleep(0.01)
        self.db.create_record("2026-11-05", "单位刷卡", "另一单位", "李四", [ITEM], operator="张三")
        new = backup.exit_backup(self.db_path)
        self.assertIsNotNone(new, "数据库有变更时必须补一份")
        self.assertNotEqual(new, old)

    def test_missing_database_is_not_an_error(self):
        self.assertIsNone(backup.create_backup(Path(self.temp.name) / "nope.db"))
        self.assertIsNone(backup.startup_backup(Path(self.temp.name) / "nope.db"))

    def test_prune_keeps_only_latest(self):
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        for i in range(5):
            (self.backup_dir / f"ledger-2026010{i + 1}-010101.db").write_bytes(b"x")
        removed = backup.prune_backups(self.db_path, keep=2)
        self.assertEqual(removed, 3)
        left = [p.name for p in backup.list_backups(self.db_path)]
        self.assertEqual(len(left), 2)
        self.assertEqual(left[0], "ledger-20260105-010101.db", "必须保留最新的")

    def test_prune_never_touches_foreign_files(self):
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        keeper = self.backup_dir / "手动备份-重要.db"
        keeper.write_bytes(b"x")
        for i in range(4):
            (self.backup_dir / f"ledger-2026010{i + 1}-010101.db").write_bytes(b"x")
        backup.prune_backups(self.db_path, keep=1)
        self.assertTrue(keeper.exists(), "用户自己放的备份文件不能删")

    def test_broken_backup_is_removed(self):
        """quick_check 不通过时必须删掉坏文件，不能留着冒充好备份。"""
        with mock.patch("ledger.backup._quick_check", return_value="corrupt"):
            result = backup.create_backup(self.db_path)
        self.assertIsNone(result)
        self.assertEqual(list(self.backup_dir.glob("ledger-*.db")), [])

    def test_failed_backup_leaves_no_partial_file(self):
        """写盘中途失败：不能留下半截文件，更不能让它顶掉当天的备份。

        这是真实故障形态——sqlite3.connect 会先建空文件，backup() 再中途抛错。
        残留文件名字合法、时间最新，会让 has_backup_for 误判为"今天备份过了"，
        结果启动和退出双双跳过，当天等于完全没有备份。
        """
        real_connect = sqlite3.connect

        class FailingSource:
            def __init__(self, conn):
                self._conn = conn

            def backup(self, *args, **kwargs):
                raise sqlite3.OperationalError("disk I/O error（模拟写盘中断）")

            def close(self):
                self._conn.close()

        def fake_connect(path, *args, **kwargs):
            conn = real_connect(path, *args, **kwargs)
            return FailingSource(conn) if str(path) == str(self.db_path) else conn

        with mock.patch("ledger.backup.sqlite3.connect", side_effect=fake_connect):
            result = backup.create_backup(self.db_path)

        self.assertIsNone(result)
        self.assertEqual(list(self.backup_dir.glob("ledger-*.db")), [], "半截文件必须删除")
        self.assertFalse(backup.has_backup_for(self.db_path), "失败的备份不能算今天已备份")

        # 关键：后续启动备份必须能正常补上，而不是被那个坏文件挡掉
        fresh = backup.startup_backup(self.db_path)
        self.assertIsNotNone(fresh, "当天必须还能补出有效备份")
        self.assertTrue(backup.is_intact(fresh))

    def test_zero_byte_backup_is_ignored(self):
        """0 字节文件（历史遗留）不算备份，也不会挡住新备份。"""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        junk = self.backup_dir / f"ledger-{date.today():%Y%m%d}-000001.db"
        junk.write_bytes(b"")

        self.assertIsNone(backup.latest_backup(self.db_path), "0 字节不能当最新备份")
        self.assertFalse(backup.has_backup_for(self.db_path))

        fresh = backup.startup_backup(self.db_path)
        self.assertIsNotNone(fresh)
        self.assertTrue(backup.is_intact(fresh))
        self.assertFalse(junk.exists(), "空文件应在下次备份时被清掉")

    def test_corrupt_backup_is_quarantined(self):
        """内容损坏但大小非 0 的备份：改名留档，不再参与判定。"""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        junk = self.backup_dir / "ledger-20260101-000000.db"
        junk.write_bytes(b"this is not a sqlite database" * 100)

        self.assertFalse(backup.is_intact(junk))
        self.assertFalse(backup.has_backup_for(self.db_path, day=date(2026, 1, 1)))
        self.assertFalse(junk.exists(), "坏备份应改名")
        self.assertTrue((self.backup_dir / "ledger-20260101-000000.db.bad").exists())
        self.assertIsNone(backup.latest_backup(self.db_path))

    def test_exit_backup_replaces_corrupt_latest(self):
        """最新一份是坏的时，退出备份不能因为"已有备份"而跳过。"""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        junk = self.backup_dir / f"ledger-{date.today():%Y%m%d}-000002.db"
        junk.write_bytes(b"broken" * 200)

        fresh = backup.exit_backup(self.db_path)
        self.assertIsNotNone(fresh, "坏备份存在时仍必须补一份")
        self.assertTrue(backup.is_intact(fresh))

    def test_intact_requires_readable_database(self):
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        good = backup.create_backup(self.db_path)
        self.assertTrue(backup.is_intact(good))
        self.assertFalse(backup.is_intact(self.backup_dir / "不存在.db"))
        empty = self.backup_dir / "empty.db"
        empty.write_bytes(b"")
        self.assertFalse(backup.is_intact(empty))


class SingleInstanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.lock_dir = Path(self.temp.name) / "lock"
        self.env = mock.patch.dict(os.environ, {single_instance.LOCK_DIR_ENV: str(self.lock_dir)})
        self.env.start()
        os.environ.pop(single_instance.SKIP_ENV, None)

    def tearDown(self):
        self.env.stop()
        os.environ.pop(single_instance.SKIP_ENV, None)
        self.temp.cleanup()

    def test_second_instance_is_rejected(self):
        first = single_instance.acquire()
        self.assertIsNotNone(first)
        try:
            self.assertIsNone(single_instance.acquire(), "同一台机器不允许开第二个实例")
        finally:
            first.unlock()

    def test_lock_released_after_unlock(self):
        first = single_instance.acquire()
        first.unlock()
        again = single_instance.acquire()
        self.assertIsNotNone(again)
        again.unlock()

    def test_lock_file_location(self):
        lock = single_instance.acquire()
        try:
            self.assertTrue((self.lock_dir / "app.lock").exists())
        finally:
            lock.unlock()

    def test_holder_pid_is_readable(self):
        """第二个实例要在日志里写清是哪个进程占着锁，PID 必须读得出来。"""
        lock = single_instance.acquire()
        try:
            self.assertEqual(single_instance.holder_pid(), os.getpid())
        finally:
            lock.unlock()
        self.assertIsNone(single_instance.holder_pid(), "释放后锁文件应被清掉")

    def test_skip_env_for_automation(self):
        os.environ[single_instance.SKIP_ENV] = "1"
        self.assertIsNotNone(single_instance.acquire())
        self.assertIsNotNone(single_instance.acquire())

    def test_detail_reports_holder(self):
        """被占用时要能说清是"谁"占着——不能只有一句"已经在运行"。"""
        first = single_instance.acquire()
        try:
            lock, kind, reason = single_instance.acquire_detail()
            self.assertIsNone(lock)
            self.assertEqual(kind, "held")
            self.assertIn(str(os.getpid()), reason)
        finally:
            first.unlock()

    def test_detail_distinguishes_creation_failure(self):
        """锁文件建不起来 ≠ 已有实例在跑。

        以前两种情况都返回 None，界面一律提示"程序已经在运行"，前台去任务栏
        永远找不到那个窗口。这里把"创建失败"单独标成 failed，好让界面说实话。
        """
        class _BrokenLock:
            def __init__(self, _path):
                pass

            def setStaleLockTime(self, _ms):
                pass

            def tryLock(self, _wait):
                return False

            def error(self):
                return "permission"

        with mock.patch.object(single_instance, "QLockFile", _BrokenLock):
            lock, kind, reason = single_instance.acquire_detail()
        self.assertIsNone(lock)
        self.assertEqual(kind, "failed")
        self.assertIn("permission", reason)
        self.assertIn("创建失败", reason)

    def test_detail_degrades_when_directory_unusable(self):
        """数据目录建不出来时退化启动，不能因此打不开软件。"""
        blocked = Path(self.temp.name) / "not_a_dir"
        blocked.write_text("x", encoding="utf-8")   # 用文件占住目录名，mkdir 必失败
        lock, kind, reason = single_instance.acquire_detail(blocked / "app.lock")
        self.assertIsNotNone(lock, "退化时仍要返回可用对象，否则程序打不开")
        self.assertEqual(kind, "ok")
        self.assertIn("数据目录不可用", reason)


if __name__ == "__main__":
    unittest.main()
