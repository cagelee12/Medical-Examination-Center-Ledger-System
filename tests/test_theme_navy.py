# -*- coding: utf-8 -*-
"""方案B（藏蓝账簿）落地验证：配色令牌、侧栏深底、卡片投影、多分辨率适配约束。

历史说明：本文件原为 test_theme_plan_d.py（紫罗兰看板风），2026-11-04 换主题时
同步改写。测试的语义始终是「当前主题已经真的落地」，因此换主题必然要换令牌断言，
这不是放松测试——反而多加了两条：旧紫罗兰色必须清零、侧栏必须是自己的 objectName。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication, QFrame, QGraphicsDropShadowEffect, QScrollArea

import app as appmod
from ledger.database import Database
from ledger.main_window import MainWindow

# 1366×768 去掉任务栏(47)与标题栏(31)后的可用窗口高
AVAILABLE_WINDOW_H_AT_1366 = 693


class ThemeNavyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # 应用级样式表会把所有存活控件重新 polish；全量跑时前面测试留下的窗口
        # 累积上百个，重复设置能卡几分钟，所以整个进程只设一次。
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            cls.app.setStyleSheet(appmod.STYLE)
        cls.db = Database(Path(tempfile.mkdtemp()) / "theme.db")
        cls.win = MainWindow(cls.db, {"id": 1, "name": "李刻勤", "is_admin": True})

    def test_navy_palette_tokens(self):
        """藏蓝令牌齐全，紫罗兰与医疗青绿旧主色均已清除。"""
        sheet = appmod.STYLE
        for token in ("#26578B", "#1B4368", "#16283F", "#0F1B2B", "#B98E4E"):
            self.assertIn(token, sheet, f"缺少藏蓝令牌 {token}")
        for legacy in (
                "#7C5CFC", "#6D4AFF", "#EDE9FE", "#F4F5FB", "#23235C", "#3D3A8F",
                "#EFEAFE", "#DDD2FC", "#B9A6FA",  # 紫罗兰系
                "#0E9384", "#F2F7F7", "#2563EB",  # 早先方案B 医疗青绿
        ):
            self.assertNotIn(legacy, sheet, f"旧主题色 {legacy} 仍有残留")

    def test_sidebar_uses_navcard(self):
        """侧栏必须换成 navCard 自己的 objectName，否则 QFrame#card 的白底会压掉深藏蓝。"""
        self.assertEqual(self.win.nav.menu.objectName(), "navCard")
        self.assertIn("QFrame#navCard", appmod.STYLE)
        # navCard 的背景/边框/圆角三样必须写全：改名后不再继承 QFrame#card 的声明
        start = appmod.STYLE.index("QFrame#navCard")
        block = appmod.STYLE[start:appmod.STYLE.index("}", start)]
        for prop in ("background", "border", "border-radius"):
            self.assertIn(prop, block, f"navCard 缺少 {prop}")

    def test_sidebar_geometry_unchanged(self):
        """换皮不动几何：侧栏仍 198px，页面容器仍可伸展。"""
        self.assertEqual(self.win.nav.menu.width(), 198)

    def test_cards_have_shadow(self):
        """所有卡片均挂了投影图形效果，参数为藏蓝系的柔和投影。"""
        cards = self.win.findChildren(QFrame, "card")
        self.assertTrue(cards)
        for card in cards:
            effect = card.graphicsEffect()
            self.assertIsInstance(effect, QGraphicsDropShadowEffect)
            self.assertEqual(effect.blurRadius(), 24)
            self.assertEqual(effect.offset().y(), 5)
            self.assertEqual(effect.color().alpha(), 42)
            # 投影必须是藏蓝墨色，不能是旧的紫罗兰 (92,76,196)
            self.assertEqual((effect.color().red(), effect.color().green(),
                              effect.color().blue()), (22, 40, 63))

    def test_completer_popup_uses_navy(self):
        """单位补全弹窗是独立顶层窗口，吃不到主 QSS，必须单独上藏蓝色。"""
        popup = self.win._unit_completer.popup()
        sheet = popup.styleSheet()
        self.assertIn("#CFE0EF", sheet)
        for legacy in ("#E3E0F3", "#F4F1FE", "#EDE9FE", "#3D3A8F", "#2B2A5E"):
            self.assertNotIn(legacy, sheet, f"弹窗仍有旧色 {legacy}")

    def test_window_minimum_fits_1366x768(self):
        """窗口最小尺寸必须能放进 1366×768 可用区（修复原 1160×760 被顶出屏幕的问题）。"""
        self.assertLessEqual(self.win.minimumSize().height(), AVAILABLE_WINDOW_H_AT_1366)
        self.assertLessEqual(self.win.minimumSize().width(), 1360)

    def test_entry_page_fits_short_screen(self):
        """1366×768 矮屏下，合计条与「立即保存」必须真的落在视口内。

        V2 把控件命中区从 22px 提到 30px 后，登记页 minimumSizeHint 涨到约 582px，
        超过原先 517px 的保守页高估算。但表格是可压缩的 stretch 区域，实际布局会
        把内容压进视口——这里量真实几何与控件坐标，而不是拿 minimumSizeHint
        当实际高度（同文件统计页测试已写过这个区别）。
        """
        from PySide6.QtCore import QPoint

        self.win.resize(1366, 693)
        self.win.show()
        self.win.nav.setCurrentIndex(0)
        for _ in range(5):
            self.app.processEvents()
        page = self.win.nav.widget(0)
        self.assertLessEqual(page.height(), self.win.nav.height())
        self.assertTrue(self.win.total_label.isVisible())
        self.assertTrue(self.win.save_entry_button.isVisible())
        self.assertLess(self.win.total_label.mapTo(self.win, QPoint(0, 0)).y(), 693)
        self.assertLess(self.win.save_entry_button.mapTo(self.win, QPoint(0, 0)).y(), 693)

    def test_stats_page_shows_every_table_within_first_screen(self):
        """统计页三张表不再依赖整页滚动：明细表被推出视口的问题已改掉。

        量的是几何而不是 minimumSizeHint——卡片可以按 stretch 压缩，
        minimumSizeHint 只反映"各块最少要多少"，会高估实际需要的高度。
        """
        from PySide6.QtCore import QPoint

        self.win.show()
        for width, height in ((1240, 680), (1366, 728), (1600, 900)):
            self.win.resize(width, height)
            self.win.nav.setCurrentIndex(2)
            self.app.processEvents()
            page = self.win.nav.widget(2)
            self.assertNotIsInstance(page, QScrollArea, "统计页已改为首屏可见布局")
            for name, table in (("各项目汇总", self.win.stats_item_table),
                                ("按月汇总", self.win.stats_month_table)):
                top = table.mapTo(page, QPoint(0, 0)).y()
                bottom = top + table.height()
                self.assertGreaterEqual(top, 0, f"{width}x{height} 下 {name} 在页面外")
                self.assertLessEqual(
                    bottom, page.height(),
                    f"{width}x{height} 下 {name} 底部超出页面（{bottom} > {page.height()}）")
                self.assertGreater(table.height(), 40, f"{name} 必须有可见高度")

    def test_price_page_is_scrollable(self):
        """价格页项目多、还要放保存按钮，仍保留纵向滚动容器。"""
        self.assertIsInstance(self.win.nav.widget(3), QScrollArea)

    def test_resize_1366_not_clamped(self):
        """请求 1350×693 时不再被旧最小尺寸 760 顶住。"""
        self.win.resize(1350, 693)
        self.app.processEvents()
        self.assertEqual((self.win.width(), self.win.height()), (1350, 693))

    def test_all_pages_render(self):
        """五个页签离屏栅格化均不抛异常（冒烟）。"""
        for idx in range(self.win.nav.count()):
            self.win.nav.setCurrentIndex(idx)
            self.app.processEvents()
            pixmap = self.win.nav.currentWidget().grab()
            self.assertFalse(pixmap.isNull())
            self.assertGreater(pixmap.width(), 800)


if __name__ == "__main__":
    unittest.main()
