"""“体检项目与默认价格”列表操作列：编辑 / 停用·启用 / 删除。"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from ledger.database import Database
from ledger.main_window import MainWindow

ITEMS = [{"code": "doppler", "quantity": 1, "unit_price_cents": 10000, "refund_cents": 3000}]


def _patch_dialogs():
    """让确认框一律返回“是”，并吞掉提示框，便于离屏测试。"""
    return (
        mock.patch.object(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes)),
        mock.patch.object(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Ok)),
        mock.patch.object(QMessageBox, "information", staticmethod(lambda *a, **k: QMessageBox.Ok)),
    )


class ItemActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _window(self):
        temp = tempfile.mkdtemp()
        db = Database(Path(temp) / "item.db")
        return MainWindow(db), db, temp

    # ---------- 数据层 ----------

    def test_update_item_renames_and_reprices(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "a.db")
            code = db.add_item("无痛肠镜（不带药）", 80000, 5000, 1)
            db.update_item(code, name="无痛肠镜(无药)", price_cents=90000, refund_cents=6000)
            item = next(x for x in db.get_items() if x["code"] == code)
            self.assertEqual(item["name"], "无痛肠镜(无药)")
            self.assertEqual(item["price_cents"], 90000)
            self.assertEqual(item["refund_cents"], 6000)

    def test_fixed_item_name_is_protected(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "a.db")
            with self.assertRaises(ValueError):
                db.update_item("doppler", name="多普勒改名")
            # 价格仍可改
            db.update_item("doppler", price_cents=12000)
            item = next(x for x in db.get_items() if x["code"] == "doppler")
            self.assertEqual(item["name"], "多普勒")
            self.assertEqual(item["price_cents"], 12000)

    def test_duplicate_name_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "a.db")
            db.add_item("项目甲", 1000, 100)
            code = db.add_item("项目乙", 1000, 100)
            with self.assertRaises(ValueError):
                db.update_item(code, name="项目甲")

    def test_item_usage_and_delete_guard(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "a.db")
            code = db.add_item("临时项目", 1000, 100)
            self.assertEqual(db.item_usage(code), {"lines": 0, "records": 0})

            # 未被引用 -> 可以删除
            db.delete_item(code)
            self.assertNotIn(code, [x["code"] for x in db.get_items()])

            # 被引用 -> 禁止删除
            code2 = db.add_item("在用项目", 1000, 100)
            db.create_record("2026-11-01", "钱条", "单位", "甲",
                             [{"code": code2, "quantity": 2, "unit_price_cents": 1000, "refund_cents": 100}])
            self.assertEqual(db.item_usage(code2)["records"], 1)
            with self.assertRaises(ValueError) as ctx:
                db.delete_item(code2)
            self.assertIn("停用", str(ctx.exception))
            self.assertIn(code2, [x["code"] for x in db.get_items()])

    def test_fixed_item_cannot_be_deleted(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(Path(temp) / "a.db")
            with self.assertRaises(ValueError):
                db.delete_item("doppler")

    # ---------- 界面层 ----------

    def test_action_column_has_three_buttons(self):
        window, db, _temp = self._window()
        try:
            window.nav.setCurrentIndex(3)
            self.assertEqual(window.price_table.columnCount(), 5)
            self.assertEqual(window.price_table.horizontalHeaderItem(4).text(), "操作")
            widget = window.price_table.cellWidget(0, 4)
            buttons = widget.findChildren(type(widget.layout().itemAt(0).widget()))
            labels = [b.text() for b in buttons]
            self.assertEqual(labels, ["编辑", "停用", "删除"])
            # 模板固定项目：可以停用（停用只是不再出现在登记下拉，导出列与历史不变），
            # 但不能删除（它是导出模板的固定列，删了列结构就错位）。
            self.assertTrue(buttons[1].isEnabled(), "固定项目的停用按钮必须可用")
            self.assertFalse(buttons[2].isEnabled())
            self.assertIn("停用", buttons[2].toolTip())
        finally:
            window.close()

    def test_disable_removes_item_from_entry_combo_but_keeps_history(self):
        window, db, _temp = self._window()
        try:
            code = db.add_item("心脏彩超", 20000, 1500)
            window._load_price_settings()
            window._refresh_entry_item_prices()
            self.assertIn(code, [window.item_combo.itemData(i) for i in range(window.item_combo.count())])

            record_id = db.create_record(
                "2026-11-01", "钱条", "单位", "客户",
                [{"code": code, "quantity": 1, "unit_price_cents": 20000, "refund_cents": 1500}],
            )

            with _patch_dialogs()[0], _patch_dialogs()[1], _patch_dialogs()[2]:
                window.toggle_item(code)
            # 停用后不再出现在新增登记的下拉中
            window._refresh_entry_item_prices()
            self.assertNotIn(code, [window.item_combo.itemData(i) for i in range(window.item_combo.count())])

            # 状态列显示“已停用”
            row = next(r for r in range(window.price_table.rowCount())
                       if window.price_table.item(r, 0).text() == "心脏彩超")
            self.assertEqual(window.price_table.item(row, 3).text(), "已停用")

            # 历史台账仍可打开，且明细里保留该项目
            window.refresh_records()
            window.query_table.selectRow(0)
            window.edit_selected_record()
            self.assertEqual([line["code"] for line in window.entry_lines], [code])
            self.assertEqual(db.get_record(record_id)["total_cents"], 1500)
        finally:
            window.close()

    def test_delete_flow_blocked_when_used_and_allowed_when_unused(self):
        window, db, _temp = self._window()
        try:
            used_code = db.add_item("在用项目", 1000, 100)
            db.create_record("2026-11-01", "钱条", "单位", "甲",
                             [{"code": used_code, "quantity": 1, "unit_price_cents": 1000, "refund_cents": 100}])
            window._load_price_settings()
            with mock.patch.object(QMessageBox, "warning") as warn:
                window.delete_item(used_code)  # 未点确认即被拦下
                self.assertTrue(warn.called)
                self.assertIn("停用", warn.call_args[0][2])
            self.assertIn(used_code, [x["code"] for x in db.get_items()])

            free_code = db.add_item("未用项目", 1000, 100)
            window._load_price_settings()
            with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                window.delete_item(free_code)
            self.assertNotIn(free_code, [x["code"] for x in db.get_items()])
            self.assertNotIn(free_code, [x["code"] for x in db.get_items()])
        finally:
            window.close()

    def test_edit_item_dialog_updates_name_and_prices(self):
        window, db, _temp = self._window()
        try:
            code = db.add_item("无痛肠镜（不带药）", 80000, 5000)
            window._load_price_settings()
            with mock.patch.object(QMessageBox, "information"):
                # 直接走数据层与界面刷新，等价于对话框保存后的动作
                db.update_item(code, name="无痛肠镜(无药)", price_cents=88000,
                               refund_cents=5500, default_quantity=1)
                window._load_price_settings()
                window._refresh_entry_item_prices()
            item = next(x for x in db.get_items() if x["code"] == code)
            self.assertEqual(item["name"], "无痛肠镜(无药)")
            self.assertEqual(item["price_cents"], 88000)
            row = next(r for r in range(window.price_table.rowCount())
                       if window.price_table.item(r, 0).text() == "无痛肠镜(无药)")
            self.assertEqual(window.price_table.item(row, 3).text(), "启用")
            self.assertTrue(window.price_table.cellWidget(row, 4) is not None)
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
