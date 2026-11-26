# -*- coding: utf-8 -*-
"""返款（折后合计）不能大于实收 —— 比实收多就是这一单在赔钱。

业务背景：折后金额是给检查科室的诊断费/返款，实收是病人实际交的钱。
如果返款比实收还多，这一单是亏的，多半是折后金额填多了一位，或实收漏收。

口径用**整单**而不是逐行：有的项目折后偏高、有的偏低，只要合计不超就不算亏；
逐行拦会把正常的"某项目给多一点"当成错误。

拦截分两层：
  · 数据层 `create_record / update_record / append_record_items` 写库后按库里
    实际明细重算，超了抛 LossError，事务整体回滚（不会留下半条账）；
  · 界面层保存前预检，手工保存弹确认、自动保存只提示不打断。
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

import app as appmod
from ledger.database import Database, LossError, record_loss_cents
from ledger.main_window import SAVE_CANCEL, SAVE_FAIL, MainWindow


def line(code="chest", price=4700, final=800, qty=1):
    return {"code": code, "quantity": qty, "unit_price_cents": price,
            "final_amount_cents": final}


class LossGuardDataTests(unittest.TestCase):
    """数据层：亏损一律拒绝写库。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "loss.db")

    def tearDown(self):
        self._temp.cleanup()

    def test_profit_record_saves(self):
        rid = self.db.create_record("2026-11-15", "单位刷卡", "甲公司", "张三",
                                    [line(final=800)], operator="李刻勤")
        self.assertEqual(self.db.get_record(rid)["total_cents"], 800)

    def test_loss_record_is_blocked(self):
        with self.assertRaises(LossError) as ctx:
            self.db.create_record("2026-11-15", "单位刷卡", "甲公司", "张三",
                                  [line(final=8000)], operator="李刻勤")
        self.assertIn("会亏", str(ctx.exception))
        self.assertIn("33.00", str(ctx.exception))

    def test_blocked_record_leaves_nothing_behind(self):
        """抛错要连带回滚，不能留半条账。"""
        with self.assertRaises(LossError):
            self.db.create_record("2026-11-15", "单位刷卡", "甲公司", "张三",
                                  [line(final=8000)], operator="李刻勤")
        self.assertEqual(self.db.list_records(), [])

    def test_allow_loss_lets_it_through(self):
        """历史脏数据 / 真的亏本做活动：明确放行才能存。"""
        rid = self.db.create_record("2026-11-15", "单位刷卡", "甲公司", "张三",
                                    [line(final=8000)], operator="李刻勤",
                                    allow_loss=True)
        self.assertEqual(self.db.get_record(rid)["total_cents"], 8000)

    def test_equal_is_allowed(self):
        """刚好相等不算亏。"""
        rid = self.db.create_record("2026-11-15", "单位刷卡", "甲公司", "张三",
                                    [line(final=4700)], operator="李刻勤")
        self.assertEqual(self.db.get_record(rid)["total_cents"], 4700)

    def test_package_record_compares_against_package_price(self):
        """套餐账：实收是打包价 80，不是标价合计 60 —— 折后 81 要拦。"""
        with self.assertRaises(LossError) as ctx:
            self.db.create_record(
                "2026-11-15", "单位刷卡", "", "李四",
                [line("general", 2000, 4000, 1), line("chest", 4000, 4100, 1)],
                operator="李刻勤", charge_cents=8000, package_name="健康证")
        self.assertIn("实收 80.00", str(ctx.exception))

    def test_package_record_under_price_saves(self):
        rid = self.db.create_record(
            "2026-11-15", "单位刷卡", "", "李四",
            [line("general", 2000, 3000, 1), line("chest", 4000, 4000, 1)],
            operator="李刻勤", charge_cents=8000, package_name="健康证")
        self.assertEqual(self.db.get_record(rid)["total_cents"], 7000)

    def test_append_cannot_push_into_loss(self):
        """补录加一行大折后，把整单做成亏的，要拒绝。"""
        rid = self.db.create_record("2026-11-15", "单位刷卡", "甲公司", "张三",
                                    [line(final=800)], operator="李刻勤")
        actor = {"id": 1, "name": "王梦", "is_admin": False}
        with self.assertRaises(LossError):
            self.db.append_record_items(rid, new_items=[line(final=9000)], actor=actor)
        self.assertEqual(len(self.db.get_record(rid)["items"]), 1, "失败的追加不能留下")

    def test_record_loss_cents_math(self):
        self.assertEqual(record_loss_cents(None, [line(final=800)]), 800 - 4700)
        self.assertEqual(record_loss_cents(8000, [line("general", 2000, 8100)]), 100)


class LossGuardUiTests(unittest.TestCase):
    """界面层：手工保存弹确认，自动保存只提示。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "ui.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        self.user = self.db.verify_user("李刻勤", "1234")
        self.asks = []
        self.answer = QMessageBox.No
        self._patches = [
            mock.patch.object(QMessageBox, "information", return_value=QMessageBox.Ok),
            mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok),
            # 亏损确认走的是 QMessageBox 实例（为了控制正文宽度），
            # 所以拦 exec 而不是静态的 question；
            # question 仍要兜住「放弃未保存内容」这类静态询问，否则会弹真模态框卡住测试
            mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes),
            mock.patch.object(QMessageBox, "exec", self._exec_hook()),
        ]
        for patch in self._patches:
            patch.start()
        self.win = MainWindow(self.db, self.user)

    def tearDown(self):
        for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
            timer = getattr(self.win, attr, None)
            if timer is not None:
                timer.stop()
        # 必须先关窗再撤 mock：entry_dirty 还在时 closeEvent 会弹
        # "放弃未保存内容吗"，mock 撤了就变成真模态框，整个测试挂死。
        self.win.close()
        for patch in self._patches:
            patch.stop()
        self._temp.cleanup()

    def _exec_hook(self):
        """拦 QMessageBox.exec：记录标题与正文，直接返回预设按钮。"""
        def hook(box):
            self.asks.append((box.windowTitle(), box.text()))
            return self.answer
        return hook

    def _fill(self, name, price, final):
        self.win.new_record()
        self.win.date_edit.setDate(QDate(2026, 11, 15))
        self.win.channel_combo.setCurrentIndex(
            self.win.channel_combo.findData("单位刷卡"))
        self.win.name_edit.setText(name)
        self.win.entry_lines = [line(price=price, final=final)]
        self.win.refresh_entry_table()

    def test_manual_save_asks_before_saving_loss(self):
        self.answer = QMessageBox.No
        self._fill("甲", 4700, 8000)
        self.win.manual_save_record()

        self.assertEqual(len(self.asks), 1, "金额校验未通过时要先确认一次")
        title, body = self.asks[0]
        self.assertIn("金额校验未通过", title)
        self.assertIn("入账逻辑存在矛盾", body)
        self.assertIn("80.00", body, "正文要写出实收金额")
        self.assertIn("33.00", body, "正文要写出差额")
        self.assertIn("折后金额", body, "正文要指出核对哪个字段")
        self.assertEqual(self.db.list_records(), [], "选「否」不能写库")
        self.assertIn("金额校验未通过", self.win.autosave_label.text())

    def test_manual_save_after_confirm_writes(self):
        self.answer = QMessageBox.Yes
        self._fill("乙", 4700, 8000)
        self.win.manual_save_record()

        self.assertEqual(len(self.asks), 1)
        records = self.db.list_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["total_cents"], 8000)

    def test_normal_record_never_asks(self):
        self._fill("丙", 4700, 800)
        self.win.manual_save_record()
        self.assertEqual(self.asks, [])

    def test_autosave_defers_without_popup(self):
        """自动保存遇到亏损：不弹窗、不写库，给提示等人工改。"""
        self.answer = QMessageBox.Yes          # 就算默认为"是"也不该走到询问
        self._fill("丁", 4700, 9000)
        self.win.mark_entry_dirty()

        loop = QEventLoop()
        QTimer.singleShot(900, loop.quit)
        loop.exec()

        self.assertEqual(self.asks, [], "自动保存不该弹窗打断录入")
        self.assertEqual(self.db.list_records(), [], "也不该写库")
        self.assertIn("金额校验未通过", self.win.autosave_label.text())
        message = self.win.statusBar().currentMessage()
        self.assertIn("差额 43.00", message)
        self.assertIn("折后金额", message)

    def test_cancel_result_is_cancel_not_fail(self):
        """用户选「否」要返回 SAVE_CANCEL，不能被当成保存失败去重试。"""
        self.answer = QMessageBox.No
        self._fill("戊", 4700, 8000)
        result = self.win._save_record_now()
        self.assertEqual(result, SAVE_CANCEL)

    def test_autosave_returns_fail_not_cancel(self):
        self._fill("己", 4700, 9000)
        result = self.win._save_record_now(interactive=False)
        self.assertEqual(result, SAVE_FAIL)


if __name__ == "__main__":
    unittest.main()
