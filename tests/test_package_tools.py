# -*- coding: utf-8 -*-
"""套餐模板表的「搜索框」与「全屏查看」。

价格页右栏的套餐表原来只有一个「新增套餐」按钮：套餐多了要靠肉眼在一列里找，
也不能像旁边几张表那样放大看。这个文件盯两件事：

1. 搜索框按「套餐名称 + 包含项目」过滤，清空即恢复，增删改后不会跳回全量；
2. 「全屏查看」把同一张表搬进弹窗再搬回，行数、隐藏状态、控件都还在。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QPushButton

import app as appmod
from ledger.database import Database
from ledger.main_window import FullScreenTableDialog, MainWindow

# v1.11.0 起套餐模板从价格页拆出，独立成第 5 栏（0 起算）
PACKAGE_PAGE = 4

# 三个套餐，故意让"彩超"只出现在其中两个里，方便验证"按项目反查"
PACKAGES = [
    ("健康证", [("general", 1)]),
    ("彩超两个部位", [("ultrasound", 1), ("ultrasound", 2)]),
    ("入职套餐", [("ultrasound", 1), ("lab", 1)]),
]


class PackageToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # 应用级样式表会让所有存活控件重新 polish，整进程只设一次（全量跑能省几分钟）
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            cls.app.setStyleSheet(appmod.STYLE)
        cls.db = Database(Path(tempfile.mkdtemp()) / "pkgtools.db")
        for name, items in PACKAGES:
            cls.db.save_package(name, [
                {"code": code, "quantity": qty, "unit_price_cents": None, "refund_cents": None}
                for code, qty in items
            ], operator="李刻勤")
        cls.win = MainWindow(cls.db, {"id": 1, "name": "李刻勤", "is_admin": True})
        cls.win.resize(1420, 900)
        cls.win.show()
        cls.win.nav.setCurrentIndex(PACKAGE_PAGE)
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()

    def setUp(self):
        # 每个用例都从"无过滤"开始，互不干扰
        self.win.package_search.clear()
        self.app.processEvents()

    # -- 辅助 --

    def _visible_names(self):
        table = self.win.package_table
        return [table.item(row, 0).text()
                for row in range(table.rowCount())
                if not table.isRowHidden(row)]

    def _search(self, text):
        self.win.package_search.setText(text)
        self.app.processEvents()

    # -- 搜索框本身 --

    def test_search_box_exists_and_is_wired(self):
        box = self.win.package_search
        self.assertIsNotNone(box)
        self.assertTrue(box.isClearButtonEnabled(), "应带一键清空按钮")
        self.assertIn("套餐", box.placeholderText())
        self.assertEqual(len(self._visible_names()), 3)

    def test_filter_by_package_name(self):
        self._search("健康")
        self.assertEqual(self._visible_names(), ["健康证"])
        self._search("套餐")           # 名称里带"套餐"的只有入职套餐
        self.assertEqual(self._visible_names(), ["入职套餐"])

    def test_filter_by_contained_item(self):
        """按项目反查：哪些套餐含彩超。"""
        self._search("彩超")
        self.assertEqual(self._visible_names(), ["彩超两个部位", "入职套餐"])
        self._search("化验")
        self.assertEqual(self._visible_names(), ["入职套餐"])
        # 项目名加数量后缀也能命中（第二列存的是"彩超×2"这种展示文本）
        self._search("普检")
        self.assertEqual(self._visible_names(), ["健康证"])

    def test_clear_restores_all_rows(self):
        self._search("彩超")
        self.assertEqual(len(self._visible_names()), 2)
        self.win.package_search.clear()
        self.app.processEvents()
        self.assertEqual(len(self._visible_names()), 3)

    def test_no_match_hides_everything_and_says_so(self):
        self._search("不存在的套餐")
        self.assertEqual(self._visible_names(), [])
        # 一个都没匹配上时，状态栏要说明白，否则用户会以为套餐被删光了
        self.assertIn("匹配", self.win.statusBar().currentMessage())
        self.assertIn("0", self.win.statusBar().currentMessage())
        # 表格里再给一句提示，不用盯着状态栏
        self.assertTrue(self.win.package_empty_hint.isVisible())

    def test_clearing_search_hides_hint_and_restores_status(self):
        self._search("不存在的套餐")
        self.assertTrue(self.win.package_empty_hint.isVisible())
        self.win.package_search.clear()
        self.app.processEvents()
        self.assertFalse(self.win.package_empty_hint.isVisible())
        self.assertEqual(len(self._visible_names()), 3)
        # 常驻提示要回来，不能一直挂着"匹配 0 个"
        self.assertIn("数据保存位置", self.win.statusBar().currentMessage())

    def test_filter_survives_reload(self):
        """增删改套餐后整表重载，搜索条件必须保留。"""
        self._search("彩超")
        self.win._load_package_settings()      # 保存/停用/删除后都会走这一步
        self.app.processEvents()
        self.assertEqual(self._visible_names(), ["彩超两个部位", "入职套餐"])

    def test_other_tables_not_affected(self):
        """套餐过滤只动套餐表，台账类型表与项目表不受影响。"""
        self._search("彩超")
        channel_rows = sum(not self.win.channel_table.isRowHidden(r)
                           for r in range(self.win.channel_table.rowCount()))
        self.assertEqual(channel_rows, self.win.channel_table.rowCount())
        self.assertEqual(self.win.price_table.rowCount(), len(self.db.get_items()))

    # -- 全屏查看 --

    def test_has_own_fullscreen_button_above_table(self):
        card = self.win.package_table.parentWidget()
        table_top = self.win.package_table.mapTo(card, QPoint(0, 0)).y()
        table_left = self.win.package_table.mapTo(card, QPoint(0, 0)).x()
        table_right = table_left + self.win.package_table.width()
        candidates = []
        for button in card.findChildren(QPushButton):
            if button.objectName() != "fullscreenButton":
                continue
            pos = button.mapTo(card, QPoint(0, 0))
            if pos.y() < table_top and pos.x() + button.width() >= table_left - 24:
                candidates.append(button)
        self.assertEqual(len(candidates), 1, "套餐表应当有自己的全屏按钮")
        button = candidates[0]
        self.assertLess(button.mapTo(card, QPoint(0, 0)).y(), table_top)
        self.assertLessEqual(abs(button.mapTo(card, QPoint(0, 0)).x()
                                 + button.width() - table_right), 24)

    def test_fullscreen_round_trip_keeps_rows_and_filter(self):
        self._search("彩超")
        table = self.win.package_table
        origin_card = table.parentWidget()
        rows = table.rowCount()
        dialog = FullScreenTableDialog(table, "套餐模板", self.win)
        try:
            self.assertIs(table.parentWidget(), dialog)
            self.assertEqual(table.rowCount(), rows)
            self.assertEqual(self._visible_names(), ["彩超两个部位", "入职套餐"],
                             "全屏后过滤状态应保留")
        finally:
            dialog.restore_table()
        self.assertIs(table.parentWidget(), origin_card)
        self.assertEqual(table.rowCount(), rows)
        self.assertEqual(self._visible_names(), ["彩超两个部位", "入职套餐"])

    def test_fullscreen_dialog_title_mentions_packages(self):
        dialog = FullScreenTableDialog(self.win.package_table, "套餐模板", self.win)
        try:
            self.assertIn("套餐模板", dialog.windowTitle())
            self.assertIn("全屏查看", dialog.windowTitle())
        finally:
            dialog.restore_table()


if __name__ == "__main__":
    unittest.main()
