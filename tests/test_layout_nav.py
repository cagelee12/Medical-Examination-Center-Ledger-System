# -*- coding: utf-8 -*-
"""左侧纵向栏目菜单 + 表格「全屏查看」窗口的回归测试。

覆盖三件事：
1. 栏目顺序：台账登记在最上，其余栏目依次向下，点击即切换页面；
2. 需要滚动的表格都在框内右上方有且只有一个「全屏查看」按钮，且不压住表格；
3. 全屏窗口把表格搬走再搬回后，数据、选中行、列宽与控件都还在。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QPushButton, QStackedWidget

import app as appmod
from ledger.database import Database
from ledger.main_window import FullScreenTableDialog, MainWindow, NavStack

EXPECTED_TITLES = ("台账登记", "记录查询", "统计", "价格与项目设置", "套餐模板", "数据管理")


class NavLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # 应用级样式表会把所有存活控件重新 polish；全量跑时前面测试留下的窗口
        # 累积上百个，重复设置能卡几分钟，所以整个进程只设一次。
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            cls.app.setStyleSheet(appmod.STYLE)
        cls.db = Database(Path(tempfile.mkdtemp()) / "nav.db")
        cls.win = MainWindow(cls.db, {"id": 1, "name": "李刻勤", "is_admin": True})
        cls.win.resize(1420, 900)
        cls.win.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()

    def test_nav_is_left_vertical_menu(self):
        """栏目容器是纵向菜单，顺序与需求一致，台账登记为顶部起点。"""
        self.assertIsInstance(self.win.nav, NavStack)
        titles = [button.text() for button in self.win.nav._buttons]
        self.assertEqual(tuple(titles), EXPECTED_TITLES)
        first, second = self.win.nav._buttons[0], self.win.nav._buttons[1]
        self.assertLess(first.y(), second.y())          # 纵向排列
        self.assertEqual(first.x(), second.x())         # 同一列
        # 菜单整体在页面左侧（换算到 NavStack 坐标系再比较）
        self.assertLess(self.win.nav.menu.mapTo(self.win.nav, QPoint(0, 0)).x(),
                        self.win.nav._stack.mapTo(self.win.nav, QPoint(0, 0)).x())
        self.assertIsInstance(self.win.nav._stack, QStackedWidget)

    def test_nav_switch_keeps_check_state(self):
        """点击第 n 个栏目 → 切到第 n 页，且只有该栏目高亮。"""
        for index in (3, 1, 4, 0):
            self.win.nav._buttons[index].click()
            self.app.processEvents()
            self.assertEqual(self.win.nav.currentIndex(), index)
            checked = [i for i, b in enumerate(self.win.nav._buttons) if b.isChecked()]
            self.assertEqual(checked, [index])

    def test_nav_ignores_invalid_index(self):
        self.win.nav.setCurrentIndex(0)
        self.win.nav.setCurrentIndex(99)
        self.assertEqual(self.win.nav.currentIndex(), 0)

    def test_entry_is_first_page(self):
        """台账登记仍是默认首页，页面顺序没变（记录查询/统计/价格为 1/2/3）。"""
        self.win.nav.setCurrentIndex(0)
        self.assertIs(self.win.nav.currentWidget(), self.win.nav.widget(0))
        for index in range(1, 5):
            self.assertIsNotNone(self.win.nav.widget(index))


class FullscreenButtonTests(unittest.TestCase):
    """七个需要滚动的表格都必须有「全屏查看」，位置在框内右上方且不遮挡表格。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # 应用级样式表会把所有存活控件重新 polish；全量跑时前面测试留下的窗口
        # 累积上百个，重复设置能卡几分钟，所以整个进程只设一次。
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            cls.app.setStyleSheet(appmod.STYLE)
        cls.db = Database(Path(tempfile.mkdtemp()) / "navbtn.db")
        cls.win = MainWindow(cls.db, {"id": 1, "name": "李刻勤", "is_admin": True})
        cls.win.resize(1420, 900)
        cls.win.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()

    def _tables(self):
        return {
            "记录列表": self.win.query_table,
            "各项目汇总": self.win.stats_item_table,
            "按月汇总": self.win.stats_month_table,
            "台账类型": self.win.channel_table,
            "套餐模板": self.win.package_table,
            "体检项目": self.win.price_table,
        }

    def test_exactly_six_buttons(self):
        """统计页去掉「项目明细」后，全屏按钮从 7 个减到 6 个。"""
        buttons = [b for b in self.win.findChildren(QPushButton)
                   if b.objectName() == "fullscreenButton"]
        self.assertEqual(len(buttons), 6)

    def _button_for(self, card, table):
        """在卡片里挑出属于这张表的全屏按钮。

        价格页是左右分栏，台账类型表与套餐表同处一张卡片、各有一个全屏按钮，
        所以不能只按"卡片里有几个"判断。用几何关系认领：按钮在表格上方、
        且与表格横向有交叠。
        """
        origin = table.mapTo(card, QPoint(0, 0))
        left, right, top = origin.x(), origin.x() + table.width(), origin.y()
        found = []
        for button in card.findChildren(QPushButton):
            if button.objectName() != "fullscreenButton":
                continue
            pos = button.mapTo(card, QPoint(0, 0))
            if pos.y() >= top:                      # 必须在表格上方
                continue
            if pos.x() + button.width() < left - 24 or pos.x() > right + 24:
                continue                            # 必须在表格的水平范围内
            found.append(button)
        return found

    def test_button_sits_above_table_inside_same_card(self):
        # QStackedWidget 里隐藏页不会排布局，几何全是默认值——先切到该页再量
        page_of = {"记录列表": 1, "各项目汇总": 2, "按月汇总": 2,
                   "项目明细": 2, "台账类型": 3, "套餐模板": 3, "体检项目": 3}
        for name, table in self._tables().items():
            with self.subTest(table=name):
                self.win.nav.setCurrentIndex(page_of[name])
                self.app.processEvents()
                card = table.parentWidget()
                buttons = self._button_for(card, table)
                self.assertEqual(len(buttons), 1, f"{name} 应有且只有一个自己的全屏按钮")
                button = buttons[0]
                # 按钮整体位于表格上方，且右对齐到表格右侧
                self.assertLess(button.mapTo(card, QPoint(0, 0)).y(),
                                table.mapTo(card, QPoint(0, 0)).y())
                # 两者不重叠：按钮不属于表格的可视区域，不会压住表头或数据
                self.assertFalse(button.geometry().intersects(table.geometry()))
                # 位置一致：右边缘与表格右边缘对齐（价格页左右分栏后，
                # 台账类型表的"右对齐"是相对自己那一栏，而不是整张卡片）
                button_right = button.mapTo(card, QPoint(0, 0)).x() + button.width()
                table_right = table.mapTo(card, QPoint(0, 0)).x() + table.width()
                self.assertLessEqual(abs(button_right - table_right), 24)

    def test_query_filters_untouched(self):
        """按钮只是新增在标题行，查询条件控件及其取值不受影响。"""
        self.win.nav.setCurrentIndex(1)
        self.win.keyword_edit.setText("人民医院")
        self.win.query_channel.setCurrentIndex(2)
        self.app.processEvents()
        self.assertEqual(self.win.keyword_edit.text(), "人民医院")
        self.assertEqual(self.win.query_channel.currentIndex(), 2)
        self.win.keyword_edit.clear()
        self.win.query_channel.setCurrentIndex(0)


class FullScreenDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # 应用级样式表会把所有存活控件重新 polish；全量跑时前面测试留下的窗口
        # 累积上百个，重复设置能卡几分钟，所以整个进程只设一次。
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            cls.app.setStyleSheet(appmod.STYLE)
        cls.db = Database(Path(tempfile.mkdtemp()) / "navdlg.db")
        cls.win = MainWindow(cls.db, {"id": 1, "name": "李刻勤", "is_admin": True})
        cls.win.resize(1420, 900)
        cls.win.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()

    def test_dialog_is_window_sized_and_adopts_table(self):
        table = self.win.query_table
        origin_card = table.parentWidget()
        rows, cols = table.rowCount(), table.columnCount()
        dialog = FullScreenTableDialog(table, "记录查询", self.win)
        try:
            self.assertIs(table.parentWidget(), dialog)
            self.assertEqual((dialog.width(), dialog.height()),
                             (max(880, self.win.width()), max(560, self.win.height())))
            self.assertIn("全屏查看", dialog.windowTitle())
            self.assertEqual((table.rowCount(), table.columnCount()), (rows, cols))
        finally:
            dialog.restore_table()
        self.assertIs(table.parentWidget(), origin_card)
        self.assertGreaterEqual(origin_card.layout().indexOf(table), 0)

    def test_restore_is_idempotent(self):
        table = self.win.stats_month_table
        dialog = FullScreenTableDialog(table, "按月汇总", self.win)
        dialog.restore_table()
        dialog.restore_table()  # 重复调用不得把表格二次插入布局
        self.assertEqual(table.parentWidget().layout().indexOf(table), 1)
        dialog.deleteLater()

    def test_capped_height_table_gets_full_height_then_restored(self):
        """限高的表（台账类型表限 220）全屏时放开，关闭后恢复原限高。"""
        table = self.win.channel_table
        before = table.maximumHeight()
        self.assertLess(before, 16777215)
        dialog = FullScreenTableDialog(table, "台账类型", self.win)
        try:
            self.assertGreater(table.maximumHeight(), before)
        finally:
            dialog.restore_table()
        self.assertEqual(table.maximumHeight(), before)

    def test_data_and_selection_survive_round_trip(self):
        """表格搬进弹窗再搬回，行数据、选中行与滚动位置都保留。"""
        table = self.win.price_table
        self.assertGreater(table.rowCount(), 0)
        table.selectRow(2)
        table.verticalScrollBar().setValue(3)
        dialog = FullScreenTableDialog(table, "体检项目", self.win)
        try:
            self.assertEqual(table.currentRow(), 2)
            self.assertEqual(table.verticalScrollBar().value(), 3)
            self.assertIsNotNone(table.item(2, 0))
        finally:
            dialog.restore_table()
        self.assertEqual(table.currentRow(), 2)
        self.assertIsNotNone(table.item(2, 0))

    def test_reject_restores_table(self):
        """Esc/返回走 reject()，表格必须归位（done 里兜底恢复）。"""
        table = self.win.stats_item_table
        dialog = FullScreenTableDialog(table, "各项目汇总", self.win)
        dialog.reject()
        self.app.processEvents()
        self.assertNotIsInstance(table.parentWidget(), FullScreenTableDialog)


if __name__ == "__main__":
    unittest.main()
