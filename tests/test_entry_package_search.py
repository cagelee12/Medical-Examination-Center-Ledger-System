# -*- coding: utf-8 -*-
"""登记页「检索套餐」：位置在「套用」后面，规则与「检索项目」一致。

前台的实际用法是"打两个字 → 直接点套用"：输入即筛下拉，命中后自动停在
第一个匹配的套餐上，所以套用按钮会跟着亮起来，不再需要先点开下拉挑一项。
"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import app as appmod
from ledger.database import Database
from ledger.main_window import MainWindow


class EntryPackageSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "pkg.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        user = self.db.verify_user("李刻勤", "1234")
        for name, charge in (("健康证", 8000), ("入职体检", 15000), ("年度体检", 30000)):
            self.db.save_package(name, [{"code": "chest", "quantity": 1}],
                                 charge_cents=charge)
        self.win = MainWindow(self.db, user)
        self.win.show()
        self.app.processEvents()

    def tearDown(self):
        for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
            timer = getattr(self.win, attr, None)
            if timer is not None:
                timer.stop()
        self.win.close()
        self.temp.cleanup()

    def _search(self, text):
        self.win.entry_package_search.setText(text)
        self.app.processEvents()
        combo = self.win.package_combo
        return [combo.itemText(i) for i in range(1, combo.count())]

    def test_starts_with_all_packages(self):
        self.assertEqual(len(self._search("")), 3)

    def test_filters_by_chinese_name(self):
        names = self._search("体检")
        self.assertEqual(names, ["入职体检（1 项）", "年度体检（1 项）"])

    def test_filters_by_pinyin_initials(self):
        self.assertEqual(self._search("jkz"), ["健康证（1 项）"])
        self.assertEqual(self._search("rztj"), ["入职体检（1 项）"])

    def test_single_match_is_selected_automatically(self):
        self._search("jkz")
        self.assertEqual(self.win.package_combo.currentText(), "健康证（1 项）")
        self.assertTrue(self.win.apply_package_button.isEnabled(),
                        "命中后应能直接点套用")

    def test_no_match_says_so_and_disables_apply(self):
        self.assertEqual(self._search("zzzz"), [])
        self.assertEqual(self.win.package_combo.itemText(0), "没有匹配的套餐")
        self.assertFalse(self.win.apply_package_button.isEnabled())

    def test_clearing_restores_all(self):
        self._search("jkz")
        self.assertEqual(len(self._search("")), 3)
        self.assertEqual(self.win.package_combo.itemText(0), "选择套餐模板…")

    def test_apply_after_search_brings_in_items(self):
        self._search("jkz")
        self.win.apply_package()
        self.app.processEvents()
        self.assertEqual(len(self.win.entry_lines), 1)
        self.assertEqual(self.win.entry_package_name, "健康证")
        self.assertEqual(self.win.entry_charge_total_cents(), 8000)

    def test_name_box_is_narrower_than_package_combo(self):
        """「缩小姓名输入框」：固定 150，比套餐下拉窄。"""
        self.assertEqual(self.win.name_edit.width(), 150)
        self.assertGreater(self.win.package_combo.width(), self.win.name_edit.width())


if __name__ == "__main__":
    unittest.main()
