# -*- coding: utf-8 -*-
"""价格与项目设置页的三个回归测试。

1. 页面横向不再溢出（说明文字没换行会把整页撑到 1555px，视口只有 ~980px）；
2. 全屏查看关闭后，表格必须回到**原嵌套布局的原位置**（只查顶层布局时 index=-1，
   恢复会把它插到卡片最前面，排版全乱）；
3. 模板固定项目的「停用」按钮必须可用（原来被 setEnabled(False) 灰掉，点了没反应），
   「删除」仍禁用但要说清原因。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openpyxl import load_workbook
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

import app as appmod
from ledger.database import Database
from ledger.exporter import export_excel
from ledger.main_window import FullScreenTableDialog, MainWindow


def bootstrap_app():
    """取得 QApplication，并保证整个进程只设置一次样式。

    为什么不能只看本模块的标记：以前这里用模块级 `_STYLED`，每个测试文件各有一份，
    于是每个文件第一次调用都会再 `setStyleSheet` 一次。而 `setStyleSheet` 会把
    **当前进程里所有存活控件**重新 polish 一遍——全量跑到中段时进程里已累积上百个
    控件树，这一步从"慢几分钟"恶化成直接卡死（实测 CPU 99%、内存涨到 1.2GB）。

    改成看 QApplication 上是否已经有样式表：有就跳过。样式表是全局的，
    设一次对后续所有窗口都生效，不需要每个文件再设。
    """
    app = QApplication.instance() or QApplication([])
    if not app.styleSheet():
        app.setStyle("Fusion")
        app.setStyleSheet(appmod.STYLE)
    return app


class PricePageLayoutTests(unittest.TestCase):
    """问题一：页面横向溢出但滚不动。"""

    @classmethod
    def setUpClass(cls):
        cls.app = bootstrap_app()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "layout.db")
        self.win = MainWindow(self.db, {"id": 1, "name": "李刻勤", "is_admin": True})
        self.win.resize(1240, 760)
        self.win.show()
        self.app.processEvents()
        self.win.nav.setCurrentIndex(3)  # 价格与项目设置
        self.app.processEvents()
        self.page = self.win.nav.currentWidget()
        self.inner = self.page.widget()

    def tearDown(self):
        self.win.close()
        self.temp.cleanup()

    def test_page_fits_inside_viewport(self):
        """页面最小宽必须小于视口宽，否则右侧控件直接被裁掉。"""
        self.assertLessEqual(
            self.inner.minimumSizeHint().width(), self.page.viewport().width(),
            "价格页仍然横向溢出：说明文字或其他控件把最小宽度撑大了")

    def test_no_horizontal_scrollbar_at_min_width(self):
        self.assertFalse(self.page.horizontalScrollBar().isVisible(),
                         "最小窗口下不应出现横向滚动条（内容应当放得下）")

    def test_page_allows_horizontal_scroll_when_needed(self):
        """兜底：万一窄屏/高缩放下真放不下，要能横向滑动，而不是裁掉。"""
        self.assertEqual(self.page.horizontalScrollBarPolicy(), Qt.ScrollBarAsNeeded)

    def test_hint_labels_wrap(self):
        """说明文字必须自动换行（这是溢出的根因）。"""
        from PySide6.QtWidgets import QLabel

        hints = [w for w in self.inner.findChildren(QLabel)
                 if len(w.text()) > 40 and not w.wordWrap()]
        self.assertEqual([h.text()[:20] for h in hints], [],
                         "这些说明文字没有开启自动换行，会按整行宽度撑大页面")


class FullScreenRoundTripTests(unittest.TestCase):
    """问题二：全屏查看关闭后排版错乱。"""

    @classmethod
    def setUpClass(cls):
        cls.app = bootstrap_app()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "fs.db")
        self.win = MainWindow(self.db, {"id": 1, "name": "李刻勤", "is_admin": True})
        self.win.resize(1240, 760)
        self.win.show()
        self.app.processEvents()

    def tearDown(self):
        self.win.close()
        self.temp.cleanup()

    def test_channel_table_returns_to_left_column(self):
        """台账类型表在价格页下方的嵌套布局里，全屏返回后必须还在原位。"""
        self.win.nav.setCurrentIndex(3)
        self.app.processEvents()
        table = self.win.channel_table
        parent = table.parentWidget()
        layout, index = FullScreenTableDialog._find_owning_layout(parent.layout(), table)
        self.assertIsNotNone(layout)
        self.assertGreaterEqual(index, 0)
        before = table.mapTo(parent, table.rect().topLeft())

        dialog = FullScreenTableDialog(table, "台账类型", self.win)
        try:
            self.assertIs(table.parentWidget(), dialog)
        finally:
            dialog.restore_table()
        self.app.processEvents()

        self.assertIs(table.parentWidget(), parent, "返回后必须回到原来的父控件")
        new_layout, new_index = FullScreenTableDialog._find_owning_layout(
            parent.layout(), table)
        self.assertIs(new_layout, layout, "返回的布局和全屏前不是同一个")
        self.assertEqual(new_index, index, "返回后插错了位置")
        after = table.mapTo(parent, table.rect().topLeft())
        self.assertEqual((after.x(), after.y()), (before.x(), before.y()),
                         "返回后位置变了，排版会看起来错乱")

    def test_every_table_round_trip_keeps_its_slot(self):
        """五张会滚动的表都要能原样归位（含嵌套与非嵌套两种布局）。"""
        pages = {"记录列表": 1, "各项目汇总": 2, "按月汇总": 2,
                 "台账类型": 3, "体检项目": 3}
        tables = {
            "记录列表": self.win.query_table,
            "各项目汇总": self.win.stats_item_table,
            "按月汇总": self.win.stats_month_table,
            "台账类型": self.win.channel_table,
            "体检项目": self.win.price_table,
        }
        for name, table in tables.items():
            with self.subTest(table=name):
                self.win.nav.setCurrentIndex(pages[name])
                self.app.processEvents()
                parent = table.parentWidget()
                layout, index = FullScreenTableDialog._find_owning_layout(
                    parent.layout(), table)
                dialog = FullScreenTableDialog(table, name, self.win)
                try:
                    self.assertIs(table.parentWidget(), dialog)
                finally:
                    dialog.restore_table()
                self.app.processEvents()
                new_layout, new_index = FullScreenTableDialog._find_owning_layout(
                    parent.layout(), table)
                self.assertIs(new_layout, layout)
                self.assertEqual(new_index, index)
                self.assertEqual(table.parentWidget(), parent)

    def test_missing_layout_still_returns_table(self):
        """表格不在任何布局里时，也不能留在即将销毁的弹窗中消失。"""
        from PySide6.QtWidgets import QFrame

        holder = QFrame()
        from PySide6.QtWidgets import QTableWidget
        table = QTableWidget(1, 1)
        table.setParent(holder)
        dialog = FullScreenTableDialog(table, "孤立表", self.win)
        dialog.restore_table()
        self.assertIs(table.parentWidget(), holder)


class ItemActionButtonTests(unittest.TestCase):
    """问题三：体检项目的停用 / 删除按钮点了没用。"""

    @classmethod
    def setUpClass(cls):
        cls.app = bootstrap_app()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "items.db")
        self.custom_code = self.db.add_item("心脏彩超", 30000, 12000)
        self.win = MainWindow(self.db, {"id": 1, "name": "李刻勤", "is_admin": True})
        self.win.show()
        self.app.processEvents()
        self.win.nav.setCurrentIndex(3)
        self.app.processEvents()
        self.messages = []
        for name in ("information", "warning", "critical"):
            original = getattr(QMessageBox, name)
            setattr(QMessageBox, name,
                    staticmethod(lambda *a, _n=name, **k: self.messages.append(_n)))
            self.addCleanup(setattr, QMessageBox, name, original)
        original_q = QMessageBox.question
        QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
        self.addCleanup(setattr, QMessageBox, "question", original_q)

    def tearDown(self):
        self.win.close()
        self.temp.cleanup()

    def _row_buttons(self, code):
        items = self.db.get_items()
        row = next(i for i, item in enumerate(items) if item["code"] == code)
        widget = self.win.price_table.cellWidget(row, 4)
        self.assertIsNotNone(widget, "操作列没有按钮控件")
        return {b.text(): b for b in widget.findChildren(QPushButton)}

    def test_fixed_item_toggle_button_is_enabled(self):
        buttons = self._row_buttons("general")
        self.assertIn("停用", buttons)
        self.assertTrue(buttons["停用"].isEnabled(),
                        "模板固定项目的「停用」不能再是灰的——点了没反应就是这个原因")

    def test_fixed_item_toggle_actually_works(self):
        buttons = self._row_buttons("general")
        buttons["停用"].click()
        self.app.processEvents()
        item = next(x for x in self.db.get_items() if x["code"] == "general")
        self.assertFalse(item["enabled"], "点了停用但数据库没变")
        # 刷新后按钮变成「启用」
        self.assertIn("启用", self._row_buttons("general"))

    def test_fixed_item_delete_disabled_with_reason(self):
        buttons = self._row_buttons("general")
        self.assertFalse(buttons["删除"].isEnabled())
        self.assertIn("停用", buttons["删除"].toolTip(),
                      "删除按钮禁用时必须告诉用户改用停用，否则还是'点了没反应'")

    def test_disabled_fixed_item_shows_disabled_status(self):
        """固定项目停用后，状态列必须显示"已停用"，按钮变成「启用」。"""
        self.db.set_item_enabled("general", False)
        self.win._load_price_settings()
        items = self.db.get_items()
        row = next(i for i, item in enumerate(items) if item["code"] == "general")
        self.assertEqual(self.win.price_table.item(row, 3).text(), "已停用")
        self.assertIn("启用", self._row_buttons("general"))

    def test_custom_item_buttons_both_work(self):
        buttons = self._row_buttons(self.custom_code)
        self.assertTrue(buttons["停用"].isEnabled())
        self.assertTrue(buttons["删除"].isEnabled())
        buttons["删除"].click()
        self.app.processEvents()
        self.assertFalse(any(x["code"] == self.custom_code for x in self.db.get_items()))

    def test_disabled_fixed_item_leaves_export_untouched(self):
        """停用固定项目后：登记下拉里没有它，但导出的固定列一个不少。"""
        self.db.set_item_enabled("general", False)
        self.win._refresh_entry_item_prices()
        codes = [self.win.item_combo.itemData(i) for i in range(self.win.item_combo.count())]
        self.assertNotIn("general", codes, "停用的项目不该再出现在登记下拉里")

        path = Path(self.temp.name) / "export.xlsx"
        export_excel(self.db, str(path))
        wb = load_workbook(path)
        headers = [wb["单位刷卡"].cell(1, c).value for c in range(1, 60)]
        self.assertIn("普检", headers, "停用不能把导出模板的固定列删掉")


if __name__ == "__main__":
    unittest.main()
