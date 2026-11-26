# -*- coding: utf-8 -*-
"""登记页与套餐页的流程测试（v1.11.0 改版）。

覆盖四件用户直接反馈过的事：
1. 单位补全选中后不能带拼音尾巴；
2. 套餐模板挪到上方表单，且能按拼音检索；
3. 点「立即保存」新建成功后清空页面并提示"保存成功"；
4. 套餐模板独立成栏目，不再挤在价格页里。
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, QModelIndex, Qt
from PySide6.QtWidgets import QApplication

import app as appmod
from ledger import seed
from ledger.database import Database
from ledger.main_window import MainWindow


def _line(code="doppler", name="多普勒", quantity=1, price=5000, refund=1000):
    return {"code": code, "name": name, "quantity": quantity,
            "unit_price_cents": price, "refund_cents": refund}


class _QtCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # 应用级样式表会 repolish 所有存活控件，全量跑时重复设置会卡几分钟，
        # 所以整个进程只设一次（与其它 UI 测试同一约定）。
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.db = Database(self.base / "ledger.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        self.user = self.db.verify_user("李刻勤", "1234")
        self.win = MainWindow(self.db, self.user)
        self.win.resize(1420, 900)
        self.win.show()
        self.app.processEvents()

    def tearDown(self):
        self.win.entry_dirty = False
        # 查询/统计页的日期防抖定时器可能在 tearDown 之后才触发，
        # 那时临时库已删，会在无关测试里打 sqlite traceback——先停掉。
        for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
            timer = getattr(self.win, attr, None)
            if timer is not None:
                timer.stop()
        self.win.close()
        self.temp.cleanup()


class UnitCompletionTests(_QtCase):
    def test_selected_unit_has_no_pinyin_tail(self):
        """选中候选后输入框只剩汉字。

        曾经的 bug：QLineEdit 会在 activated 之后再把 completionRole 的内容
        （名称 + 拼音）写一遍，界面上就成了"自来水公司 zlsgs"。
        """
        model = self.win._unit_completer.model()
        model.setUnits(["自来水公司", "保安公司"])
        self.win.unit_edit.setText("zlsgs")

        self.win._unit_completer.activated[QModelIndex].emit(model.index(0, 0))
        for _ in range(5):
            self.app.processEvents()

        self.assertEqual(self.win.unit_edit.text(), "自来水公司")

    def test_string_signal_also_strips_pinyin(self):
        """字符串重载（部分输入法只有它）同样要还原成纯名称。"""
        model = self.win._unit_completer.model()
        model.setUnits(["自来水公司"])
        self.win._unit_completer.activated[str].emit("自来水公司 zlsgs")
        for _ in range(5):
            self.app.processEvents()
        self.assertEqual(self.win.unit_edit.text(), "自来水公司")

    def test_user_retyping_is_not_clobbered(self):
        """兜底校正只擦"名称+尾巴"，用户重新输入的内容不能被覆盖。"""
        self.win.unit_edit.setText("zlsgs")
        self.win._set_unit_name("自来水公司")
        self.win.unit_edit.setText("新宇公司")     # 用户已经改成别的
        for _ in range(5):
            self.app.processEvents()
        self.assertEqual(self.win.unit_edit.text(), "新宇公司")


class EntryLayoutTests(_QtCase):
    def test_package_combo_sits_in_top_form(self):
        """套餐模板在上方表单里，与日期、姓名同属一张卡片。"""
        self.assertIs(self.win.package_combo.parentWidget(),
                      self.win.date_edit.parentWidget())
        self.assertIsNot(self.win.unit_edit.parentWidget(),
                         self.win.date_edit.parentWidget())

    def test_item_search_follows_final_amount(self):
        """检索项目紧跟在折后金额后面（同一行，x 更大）。"""
        self.assertIs(self.win.entry_item_search.parentWidget(),
                      self.win.final_spin.parentWidget())
        search_x = self.win.entry_item_search.mapTo(
            self.win.entry_item_search.parentWidget(), self.win.entry_item_search.rect().topLeft()).x()
        final_x = self.win.final_spin.mapTo(
            self.win.final_spin.parentWidget(), self.win.final_spin.rect().topLeft()).x()
        self.assertGreater(search_x, final_x)

    def test_package_combo_is_searchable(self):
        """套餐下拉可输入，检索串里带拼音首字母。"""
        self.db.save_package("健康证套餐",
                             [{"code": "doppler", "name": "多普勒", "quantity": 1,
                               "unit_price_cents": None, "refund_cents": None}],
                             "测试", operator="李刻勤")
        self.win._refresh_entry_packages()

        self.assertTrue(self.win.package_combo.isEditable())
        search = self.win.package_combo.itemData(1, Qt.UserRole + 1)
        self.assertIn("健康证套餐", search)
        self.assertIn("jkztc", search)     # 拼音首字母，用拼音也能搜到


class SaveAndResetTests(_QtCase):
    def _fill(self, unit="测试单位", name="张三"):
        self.win.unit_edit.setText(unit)
        self.win.name_edit.setText(name)
        self.win.entry_lines = [_line()]
        self.win.refresh_entry_table()

    def test_new_save_clears_page_and_reports_success(self):
        """新建保存成功 → 弹提示 + 清空，可以接着录下一笔。"""
        self._fill()
        with mock.patch("ledger.main_window.info") as info:
            self.win.manual_save_record()

        self.assertEqual(info.call_count, 1)
        self.assertEqual(info.call_args.args[1], "保存成功")
        # 页面已清空
        self.assertIsNone(self.win.current_record_id)
        self.assertEqual(self.win.unit_edit.text(), "")
        self.assertEqual(self.win.name_edit.text(), "")
        self.assertEqual(self.win.entry_lines, [])
        self.assertEqual(self.win.entry_title.text(), "新增台账")
        # 库里确实只有一条
        self.assertEqual(len(self.db.list_records()), 1)

    def test_manual_save_after_autosave_still_clears(self):
        """用户实测：录完点「立即保存」没弹框也没清空。

        根因：录到一半自动保存已经把 current_record_id 填上，点保存时
        was_new 判断为 False，走了「修改已有记录」分支，不清空也不弹提示。
        """
        self._fill()
        # 模拟真实录入：字段变化触发 500ms 后自动保存
        self.win.mark_entry_dirty()
        self.win.autosave_timer.timeout.emit()
        self.app.processEvents()
        self.assertIsNotNone(self.win.current_record_id, "自动保存应当已经落库")
        self.assertTrue(self.win.entry_is_new_session)

        with mock.patch("ledger.main_window.info") as info:
            self.win.manual_save_record()

        self.assertEqual(info.call_count, 1, "自动保存过的「新一笔」也要弹保存成功")
        self.assertEqual(info.call_args.args[1], "保存成功")
        self.assertIsNone(self.win.current_record_id)
        self.assertEqual(self.win.name_edit.text(), "")
        self.assertEqual(self.win.entry_lines, [])
        self.assertEqual(len(self.db.list_records()), 1, "不能因此多存一条")

    def test_manual_save_after_opening_existing_record_stays(self):
        """从查询页打开的老台账：保存后仍停在原记录，不清空。"""
        self._fill()
        with mock.patch("ledger.main_window.info"):
            self.win.manual_save_record()
        record_id = self.db.list_records()[0]["id"]

        self.win._open_record(record_id)
        self.assertFalse(self.win.entry_is_new_session)
        self.win.name_edit.setText("张三改")
        with mock.patch("ledger.main_window.info") as info:
            self.win.manual_save_record()

        self.assertEqual(info.call_count, 0, "修改已有记录不弹「录下一笔」提示")
        self.assertEqual(self.win.current_record_id, record_id)
        self.assertEqual(self.win.name_edit.text(), "张三改")

    def test_editing_existing_record_does_not_clear(self):
        """修改已有记录后点保存：原地保存，不弹「录下一笔」也不清空。"""
        self._fill()
        with mock.patch("ledger.main_window.info"):
            self.win.manual_save_record()
        record_id = self.db.list_records()[0]["id"]

        self.win._open_record(record_id)
        self.win.name_edit.setText("张三改")
        with mock.patch("ledger.main_window.info") as info:
            self.win.manual_save_record()

        self.assertEqual(info.call_count, 0, "修改已有记录不该弹'保存成功'")
        self.assertEqual(self.win.current_record_id, record_id)
        self.assertEqual(self.win.name_edit.text(), "张三改")

    def test_save_resets_package_selection(self):
        """保存后套餐选择回到"未选择"，避免把上一笔的套餐套到下一笔。"""
        self.db.save_package("健康证套餐",
                             [{"code": "doppler", "name": "多普勒", "quantity": 1,
                               "unit_price_cents": None, "refund_cents": None}],
                             "", operator="李刻勤")
        self.win._refresh_entry_packages()
        self.win.package_combo.setCurrentIndex(1)
        self._fill()

        with mock.patch("ledger.main_window.info"):
            self.win.manual_save_record()

        self.assertEqual(self.win.package_combo.currentIndex(), 0)
        self.assertIsNone(self.win.package_combo.currentData())


class PricePageSplitTests(_QtCase):
    def test_package_tab_is_its_own_column(self):
        """套餐模板独立成一栏，且在第 5 个位置（数据管理之前）。"""
        titles = [button.text() for button in self.win.nav._buttons]
        self.assertEqual(self.win.nav.count(), 6)
        self.assertEqual(titles[4], "套餐模板")
        self.assertEqual(titles[5], "数据管理")

        self.win.nav.setCurrentIndex(4)
        self.app.processEvents()
        page = self.win.nav.currentWidget()
        self.assertTrue(page.isAncestorOf(self.win.package_table),
                        "套餐表应该在套餐模板页里")

    def test_price_table_and_channel_table_share_page(self):
        """价目表与台账类型同页，套餐表不在这一页。"""
        self.win.nav.setCurrentIndex(3)
        self.app.processEvents()
        page = self.win.nav.currentWidget()
        self.assertTrue(page.isAncestorOf(self.win.price_table))
        self.assertTrue(page.isAncestorOf(self.win.channel_table))
        self.assertFalse(page.isAncestorOf(self.win.package_table))

    def test_price_table_keeps_five_columns(self):
        """v1.12 起价目表只维护单价与数量：每份返款、默认折后价两列已取消。"""
        self.assertEqual(self.win.price_table.columnCount(), 5)
        self.assertEqual(self.win.price_table.horizontalHeaderItem(4).text(), "操作")


class UpdateLineKeepsIdentityTests(_QtCase):
    """选中行改完点「更新选中行」，必须原地修改，不能多插一行。

    历史 bug（v1.9.6 起）：update_entry_line 用 _current_line() 整行替换，
    把数据库行 id 丢了。保存走增量更新时，这行没有 id 就被当成"新增"再插一条，
    而库里原来那行既没被改也没被点名删除、于是原样保留——一条账越改行数越多。
    实测「测试3」被改成 15 行（普检/胸透/化验各 5 份）、「张三」16 行。
    """

    def _seed(self):
        return self.db.create_record(
            "2026-11-09", "单位刷卡", "测试单位", "张三",
            [{"code": "chest", "quantity": 1, "unit_price_cents": 5000,
              "final_amount_cents": 1000},
             {"code": "lab", "quantity": 1, "unit_price_cents": 11300,
              "final_amount_cents": 3390}],
            operator="李刻勤")

    def test_update_keeps_line_id(self):
        record_id = self._seed()
        self.win._open_record(record_id)
        before = [line.get("id") for line in self.win.entry_lines]
        self.assertTrue(all(before), "打开已有记录后每行都应带数据库 id")

        self.win.entry_table.selectRow(0)
        self.win.price_spin.setValue(60.00)
        self.win.update_entry_line()

        self.assertEqual(self.win.entry_lines[0].get("id"), before[0],
                         "改内容不能丢掉行 id，否则保存时会当新增插入")

    def test_update_does_not_add_rows(self):
        record_id = self._seed()
        self.win._open_record(record_id)
        self.win.entry_table.selectRow(0)
        self.win.price_spin.setValue(60.00)
        self.win.update_entry_line()
        self.win._save_record_now()

        items = self.db.get_record(record_id)["items"]
        self.assertEqual(len(items), 2, "改一行不能变成三行")
        self.assertEqual(items[0]["unit_price_cents"], 6000, "改动应生效")

    def test_repeated_updates_stay_at_two_rows(self):
        """连续改三次也只该有两行——这是线上把 3 行改成 15 行的场景。"""
        record_id = self._seed()
        self.win._open_record(record_id)
        for price in (60.00, 70.00, 80.00):
            self.win.entry_table.selectRow(0)
            self.win.price_spin.setValue(price)
            self.win.update_entry_line()
            self.win._save_record_now()
        items = self.db.get_record(record_id)["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["unit_price_cents"], 8000)


class QueryDateFilterTests(_QtCase):
    """改日期要立刻按新范围重查，不能等用户点「查询」。"""

    def test_date_change_refreshes_without_button(self):
        for day in ("2026-11-04", "2026-11-05"):
            self.db.create_record(day, "单位刷卡", "测试单位", f"客户{day[-2:]}",
                                  [_line()], operator="李刻勤")
        self.win.refresh_records()

        self.win.query_start.setDate(QDate(2026, 11, 5))
        self.win.query_end.setDate(QDate(2026, 11, 5))
        self.app.processEvents()
        self.win._query_refresh_timer.timeout.emit()   # 不等 250ms 防抖
        self.app.processEvents()

        self.assertEqual(self.win.query_table.rowCount(), 1)
        self.assertEqual(self.win.query_table.item(0, 1).text(), "2026-11-05")


class SeedAccountTests(unittest.TestCase):
    """新电脑首次启动按 accounts_seed.json 建号。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _seeded_db(self):
        db = Database(self.base / "seed.db")
        created = seed.apply_account_seed(db)
        with db.session() as conn:
            rows = conn.execute("SELECT name, is_admin FROM users ORDER BY id").fetchall()
        return db, created, rows

    def test_seeds_25_accounts_with_exact_admins(self):
        """25 个号全建上，管理员恰好是清单里标的三个人。

        曾经的 bug：create_user 有「第一个用户自动提为管理员」的首次引导
        逻辑，清单里排第一的张双彩被凭空提成第四个管理员。
        """
        db, created, rows = self._seeded_db()
        self.assertEqual(created, 25)
        self.assertEqual(len(rows), 25)
        self.assertEqual([name for name, admin in rows if admin],
                         ["王梦", "贺天福", "李刻勤"])

    def test_seed_skips_when_users_exist(self):
        """已有账户的库绝不乱加人。"""
        db = Database(self.base / "used.db")
        db.create_user("老用户", "1234", is_admin=True)
        self.assertEqual(seed.apply_account_seed(db), 0)
        with db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)

    def test_manual_first_user_still_promoted(self):
        """手工建号的首次引导不受种子开关影响。"""
        db = Database(self.base / "manual.db")
        db.create_user("王首号", "1234")
        with db.session() as conn:
            self.assertEqual(
                conn.execute("SELECT is_admin FROM users WHERE name='王首号'").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
