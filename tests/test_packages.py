# -*- coding: utf-8 -*-
"""套餐模板 + 明细行归属权限的回归测试。

两块内容：
1. 套餐模板（packages / package_items）：维护、停用、删除、校验、套用取价；
2. 按行权限：A 建的账、B 追加的行必须由 B 自己删改（原 bug 是界面把按钮锁死）。

套餐只在录入时展开成明细行，历史记录不引用套餐——改/删套餐不影响旧账。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication, QMessageBox

import app as appmod
from ledger.database import Database
from ledger.main_window import MainWindow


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


class PackageDatabaseTests(unittest.TestCase):
    """套餐数据层：增删改查与校验规则。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "pkg.db")
        # 价格表留一组已知取值，方便断言"留空即跟随价格表"
        self.db.update_item("general", price_cents=5000, refund_cents=2000)
        self.db.update_item("chest", price_cents=8000, refund_cents=3000)
        self.db.update_item("lab", price_cents=12000, refund_cents=4000)

    def tearDown(self):
        self.temp.cleanup()

    def test_create_and_read_package(self):
        package_id = self.db.save_package(
            "健康证",
            [{"code": "chest"}, {"code": "general", "quantity": 2}, {"code": "lab"}],
            operator="张三",
        )
        package = self.db.get_package(package_id)
        self.assertEqual(package["name"], "健康证")
        self.assertEqual([x["code"] for x in package["items"]], ["chest", "general", "lab"])
        self.assertEqual(package["items"][1]["quantity"], 2)
        # 留空的价格必须是 None（= 套用时跟随当前价格表），不能落成 0
        self.assertIsNone(package["items"][0]["unit_price_cents"])
        self.assertIsNone(package["items"][0]["final_amount_cents"])
        self.assertEqual(package["created_by"], "张三")

    def test_price_override_is_kept(self):
        package_id = self.db.save_package(
            "彩超两项",
            [
                {"code": "ultrasound", "quantity": 1, "unit_price_cents": 12000,
                 "final_amount_cents": 10000},
                {"code": "ultrasound", "quantity": 1, "unit_price_cents": 8000,
                 "final_amount_cents": 6000},
            ],
        )
        package = self.db.get_package(package_id)
        self.assertEqual(len(package["items"]), 2, "同一项目不同价必须能存两行")
        self.assertEqual([x["final_amount_cents"] for x in package["items"]], [10000, 6000])

    def test_update_replaces_items(self):
        package_id = self.db.save_package("健康证", [{"code": "chest"}, {"code": "lab"}])
        self.db.save_package("健康证体检", [{"code": "general"}], package_id=package_id)
        package = self.db.get_package(package_id)
        self.assertEqual(package["name"], "健康证体检")
        self.assertEqual([x["code"] for x in package["items"]], ["general"])
        self.assertEqual(len(self.db.get_packages()), 1, "更新不能变成新增")

    def test_duplicate_name_rejected(self):
        self.db.save_package("健康证", [{"code": "chest"}])
        with self.assertRaises(ValueError):
            self.db.save_package("健康证", [{"code": "lab"}])

    def test_empty_package_rejected(self):
        with self.assertRaises(ValueError):
            self.db.save_package("空套餐", [])

    def test_unknown_item_rejected(self):
        with self.assertRaises(ValueError):
            self.db.save_package("野套餐", [{"code": "not_exist"}])

    def test_blank_name_rejected(self):
        with self.assertRaises(ValueError):
            self.db.save_package("   ", [{"code": "chest"}])

    def test_disable_hides_from_register_dropdown(self):
        package_id = self.db.save_package("健康证", [{"code": "chest"}])
        self.db.set_package_enabled(package_id, False)
        self.assertEqual(len(self.db.get_packages(include_disabled=False)), 0)
        self.assertEqual(len(self.db.get_packages(include_disabled=True)), 1)

    def test_delete_package(self):
        package_id = self.db.save_package("健康证", [{"code": "chest"}])
        self.db.delete_package(package_id)
        self.assertEqual(self.db.get_packages(), [])
        with self.assertRaises(ValueError):
            self.db.get_package(package_id)

    def test_deleting_package_leaves_history_untouched(self):
        """套餐只是录入时的展开模板，删套餐不能动已经记下的账。"""
        package_id = self.db.save_package("健康证", [{"code": "chest"}, {"code": "lab"}])
        record_id = self.db.create_record(
            "2026-11-03", "单位刷卡", "某单位", "王五",
            [{"code": "chest", "quantity": 1, "unit_price_cents": 8000, "refund_cents": 3000}],
            operator="张三",
        )
        self.db.delete_package(package_id)
        record = self.db.get_record(record_id)
        self.assertEqual([x["item_code"] for x in record["items"]], ["chest"])
        self.assertEqual(record["total_cents"], 3000)


class PackageUiTests(unittest.TestCase):
    """登记页套餐下拉 + 套用按钮。"""

    @classmethod
    def setUpClass(cls):
        cls.app = bootstrap_app()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "pkgui.db")
        self.db.update_item("general", price_cents=5000, refund_cents=2000)
        self.db.update_item("chest", price_cents=8000, refund_cents=3000)
        self.db.update_item("lab", price_cents=12000, refund_cents=4000)
        self.db.update_item("ultrasound", price_cents=10000, refund_cents=8000)
        self.user = {"id": 1, "name": "张三", "is_admin": False}
        self.win = MainWindow(self.db, self.user)
        # 模态提示会卡住测试，全部打桩
        self._patch_message_boxes()

    def tearDown(self):
        self.win.close()
        self.temp.cleanup()

    def _patch_message_boxes(self):
        self.messages = []
        for name in ("information", "warning", "critical"):
            original = getattr(QMessageBox, name)
            setattr(QMessageBox, name, staticmethod(
                lambda *args, **kwargs: self.messages.append(args[2] if len(args) > 2 else args)))
            self.addCleanup(setattr, QMessageBox, name, original)

    def test_dropdown_lists_only_enabled_packages(self):
        active = self.db.save_package("健康证", [{"code": "chest"}])
        paused = self.db.save_package("老套餐", [{"code": "lab"}])
        self.db.set_package_enabled(paused, False)
        self.win._refresh_entry_packages()
        data = [self.win.package_combo.itemData(i) for i in range(self.win.package_combo.count())]
        self.assertIn(active, data)
        self.assertNotIn(paused, data)

    def test_apply_button_enabled_only_with_selection(self):
        self.db.save_package("健康证", [{"code": "chest"}])
        self.win._refresh_entry_packages()
        self.win.package_combo.setCurrentIndex(0)  # "选择套餐模板…"
        self.assertFalse(self.win.apply_package_button.isEnabled())
        self.win.package_combo.setCurrentIndex(1)
        self.assertTrue(self.win.apply_package_button.isEnabled())

    def test_apply_expands_to_lines_with_catalogue_price(self):
        package_id = self.db.save_package(
            "健康证", [{"code": "chest"}, {"code": "general", "quantity": 2}, {"code": "lab"}])
        self.win._refresh_entry_packages()
        self.win.package_combo.setCurrentIndex(self.win.package_combo.findData(package_id))
        self.win.apply_package()
        self.assertEqual([x["code"] for x in self.win.entry_lines],
                         ["chest", "general", "lab"])
        self.assertEqual([x["quantity"] for x in self.win.entry_lines], [1, 2, 1])
        # 留空 = 跟随价格表；折后没有默认值，套用后留 0 等人工填
        self.assertEqual(self.win.entry_lines[0]["unit_price_cents"], 8000)
        self.assertEqual(self.win.entry_lines[0]["final_amount_cents"], 0)
        self.assertEqual(self.win.entry_lines[1]["final_amount_cents"], 0)
        # 行归属记在当前操作人名下
        self.assertEqual(self.win.entry_lines[0]["created_by"], "张三")

    def test_apply_uses_package_price_override(self):
        package_id = self.db.save_package(
            "彩超两项",
            [{"code": "ultrasound", "quantity": 1, "unit_price_cents": 12000,
              "final_amount_cents": 10000},
             {"code": "ultrasound", "quantity": 1, "unit_price_cents": 8000,
              "final_amount_cents": 6000}])
        self.win._refresh_entry_packages()
        self.win.package_combo.setCurrentIndex(self.win.package_combo.findData(package_id))
        self.win.apply_package()
        self.assertEqual(len(self.win.entry_lines), 2, "同项目不同价必须能落成两行")
        self.assertEqual([x["final_amount_cents"] for x in self.win.entry_lines], [10000, 6000])
        self.assertEqual(self.win.entry_total_cents(), 16000)

    def test_apply_twice_does_not_double_amount(self):
        package_id = self.db.save_package("健康证", [{"code": "chest"}, {"code": "general"}])
        self.win._refresh_entry_packages()
        self.win.package_combo.setCurrentIndex(self.win.package_combo.findData(package_id))
        self.win.apply_package()
        total_before = self.win.entry_total_cents()
        self.win.apply_package()
        self.assertEqual(len(self.win.entry_lines), 2)
        self.assertEqual(self.win.entry_total_cents(), total_before)

    def test_apply_skips_disabled_item(self):
        # 模板固定项目不允许停用，这里用自定义项目验证"停用即跳过"
        code = self.db.add_item("体检餐", 1000, 500)
        package_id = self.db.save_package("健康证", [{"code": "chest"}, {"code": code}])
        self.db.set_item_enabled(code, False)
        self.win._refresh_entry_packages()
        self.win.package_combo.setCurrentIndex(self.win.package_combo.findData(package_id))
        self.win.apply_package()
        self.assertEqual([x["code"] for x in self.win.entry_lines], ["chest"])


class LineOwnershipTests(unittest.TestCase):
    """按行权限：谁记的行谁能删改（原 bug 的回归）。"""

    @classmethod
    def setUpClass(cls):
        cls.app = bootstrap_app()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "own.db")
        self.zhang = {"id": 1, "name": "张三", "is_admin": False}
        self.li = {"id": 2, "name": "李四", "is_admin": False}
        self.record_id = self.db.create_record(
            "2026-11-03", "单位刷卡", "某单位", "王五",
            [{"code": "general", "quantity": 1, "unit_price_cents": 5000, "refund_cents": 2000}],
            operator="张三",
        )
        self._patch_message_boxes()

    def tearDown(self):
        self.temp.cleanup()

    def _patch_message_boxes(self):
        for name in ("information", "warning", "critical"):
            original = getattr(QMessageBox, name)
            setattr(QMessageBox, name, staticmethod(lambda *a, **k: None))
            self.addCleanup(setattr, QMessageBox, name, original)

    def _open_as(self, user):
        win = MainWindow(self.db, user)
        win._open_record(self.record_id)
        self.addCleanup(win.close)
        return win

    def test_open_record_selects_a_line_so_buttons_are_live(self):
        """原先一行不选，按钮全灰——用户会以为权限没修好。"""
        win = self._open_as(self.zhang)
        self.assertGreaterEqual(win.entry_table.currentRow(), 0)
        self.assertTrue(win.update_line_button.isEnabled())
        self.assertTrue(win.remove_line_button.isEnabled())

    def test_open_and_select_do_not_mark_form_dirty(self):
        """自动选中/点击行只是查看，不能把台账标成已修改（会误触发自动保存）。"""
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "chest", "quantity": 1, "unit_price_cents": 8000,
                        "refund_cents": 3000}],
            actor=self.li,
        )
        win = self._open_as(self.zhang)
        self.assertFalse(win.entry_dirty)
        self.assertFalse(win.autosave_timer.isActive())
        win.entry_table.selectRow(1)
        win.entry_table.selectRow(0)
        self.assertFalse(win.entry_dirty)
        self.assertFalse(win.autosave_timer.isActive())

    def test_appender_can_delete_own_line(self):
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "chest", "quantity": 1, "unit_price_cents": 8000,
                        "refund_cents": 3000}],
            actor=self.li,
        )
        win = self._open_as(self.li)
        line_id = win.entry_lines[1]["id"]
        self.assertTrue(win._line_editable(1))
        win.entry_table.selectRow(1)
        self.assertTrue(win.remove_line_button.isEnabled())
        win.entry_lines.pop(1)
        win.entry_deleted_ids.append(line_id)
        win.refresh_entry_table()
        self.assertTrue(win._save_record_now())
        items = self.db.get_record(self.record_id)["items"]
        self.assertEqual([x["item_code"] for x in items], ["general"],
                         "B 必须能删掉自己追加的行")

    def test_appender_cannot_delete_others_line_in_ui(self):
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "chest", "quantity": 1, "unit_price_cents": 8000,
                        "refund_cents": 3000}],
            actor=self.li,
        )
        win = self._open_as(self.li)
        win.entry_table.selectRow(0)  # 张三那一行
        self.assertFalse(win.remove_line_button.isEnabled())
        self.assertIn("张三", win.remove_line_button.toolTip())
        win.entry_table.selectRow(1)  # 自己那一行
        self.assertTrue(win.remove_line_button.isEnabled())

    def test_owner_keeps_full_edit(self):
        win = self._open_as(self.zhang)
        self.assertFalse(win.entry_locked)
        self.assertTrue(win._line_editable(0))

    def test_admin_can_touch_every_line(self):
        self.db.append_record_items(
            self.record_id,
            new_items=[{"code": "chest", "quantity": 1, "unit_price_cents": 8000,
                        "refund_cents": 3000}],
            actor=self.li,
        )
        admin = {"id": 3, "name": "李刻勤", "is_admin": True}
        win = self._open_as(admin)
        self.assertFalse(win.entry_locked)
        for row in range(len(win.entry_lines)):
            self.assertTrue(win._line_editable(row))

    def test_appender_can_apply_package_in_append_mode(self):
        """追加模式下套餐也应当可用：套用出来的行归当前操作人。"""
        package_id = self.db.save_package("胸片套餐", [{"code": "chest"}])
        win = self._open_as(self.li)
        self.assertTrue(win.entry_locked and win.entry_can_append)
        win._refresh_entry_packages()
        win.package_combo.setCurrentIndex(win.package_combo.findData(package_id))
        win.apply_package()
        self.assertEqual(len(win.entry_lines), 2)
        self.assertEqual(win.entry_lines[1]["created_by"], "李四")
        self.assertTrue(win._line_editable(1))


class PackageSettingsUiTests(unittest.TestCase):
    """价格与项目设置页右栏的套餐维护表。"""

    @classmethod
    def setUpClass(cls):
        cls.app = bootstrap_app()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "pkgset.db")
        self.win = MainWindow(self.db, {"id": 1, "name": "张三", "is_admin": False})
        for name in ("information", "warning", "critical"):
            original = getattr(QMessageBox, name)
            setattr(QMessageBox, name, staticmethod(lambda *a, **k: None))
            self.addCleanup(setattr, QMessageBox, name, original)
        original_q = QMessageBox.question
        QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
        self.addCleanup(setattr, QMessageBox, "question", original_q)

    def tearDown(self):
        self.win.close()
        self.temp.cleanup()

    def test_settings_table_lists_packages_with_actions(self):
        self.db.save_package("健康证", [{"code": "chest"}, {"code": "lab"}])
        self.win._load_package_settings()
        self.assertEqual(self.win.package_table.rowCount(), 1)
        self.assertEqual(self.win.package_table.item(0, 0).text(), "健康证")
        summary = self.win.package_table.item(0, 1).text()
        self.assertIn("胸片", summary)
        self.assertIn("化验", summary)
        self.assertIsNotNone(self.win.package_table.cellWidget(0, 4), "操作列必须有按钮")
        # 未设打包价时「实收金额」列显示占位符
        self.assertEqual(self.win.package_table.item(0, 2).text(), "—")

    def test_save_result_refreshes_both_table_and_dropdown(self):
        self.win._save_package_result({
            "name": "健康证", "note": "", "items": [{"code": "chest", "quantity": 1,
                                                     "unit_price_cents": None,
                                                     "final_amount_cents": None}],
        })
        self.assertEqual(self.win.package_table.rowCount(), 1)
        data = [self.win.package_combo.itemData(i) for i in range(self.win.package_combo.count())]
        self.assertEqual(len([x for x in data if x]), 1)

    def test_toggle_then_delete(self):
        package_id = self.db.save_package("健康证", [{"code": "chest"}])
        self.win.toggle_package(package_id)
        self.assertFalse(self.db.get_package(package_id)["enabled"])
        self.assertEqual(len(self.db.get_packages(include_disabled=False)), 0)
        self.win.delete_package(package_id)
        self.assertEqual(self.db.get_packages(), [])
        self.assertEqual(self.win.package_table.rowCount(), 0)


if __name__ == "__main__":
    unittest.main()
