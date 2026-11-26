"""逻辑复核报告（2026-11-13）四个问题的回归测试。

报告的核心批评是：416 项测试全绿，界面每次点选项目都在抛 TypeError ——
断言没落在出错的那一行。所以这里每条都断言**出错点本身**，不只断言外围数据：

A. `refresh_stats_details` 标题里的"实收合计"要能算出来（以前 int + None 直接抛）；
B. 补录模式改「实收」，保存后库里必须变（以前静默丢弃）；
C. 套餐项目删光后打包价必须失效（以前实收永远停在套餐价）；
D. 补录时同项目的第二行不能被当重复丢掉（彩超按部位）。
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from ledger.database import Database, line_charge_cents
from ledger.main_window import MainWindow


def line(code, price, final, quantity=1, charge=None, from_package=False):
    data = {"code": code, "quantity": quantity, "unit_price_cents": price,
            "final_amount_cents": final, "from_package": from_package}
    if charge is not None:
        data["charge_cents"] = charge
    return data


class ReviewFindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        import app as appmod
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "review.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        self.db.create_user("王梦", "1234")
        self.admin = self.db.verify_user("李刻勤", "1234")
        self.other = self.db.verify_user("王梦", "1234")
        self._patches = [
            mock.patch.object(QMessageBox, "information", return_value=QMessageBox.Ok),
            mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok),
            mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes),
        ]
        for patch in self._patches:
            patch.start()
        self.win = MainWindow(self.db, self.admin)

    def tearDown(self):
        for patch in self._patches:
            patch.stop()
        for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
            timer = getattr(self.win, attr, None)
            if timer is not None:
                timer.stop()
        self.win.close()
        self._temp.cleanup()

    # ---------- A ----------

    def test_stats_page_survives_unfilled_charge(self):
        """明细行都没手填实收（charge_cents=None）时，刷新统计页不能抛异常。

        2026-11-13 这里曾用 `sum(x["charge_cents"] ...)` 求项目实收，
        `int + None` 直接抛 TypeError，异常被 Qt 槽吞掉、界面表现为"点了没反应"。
        2026-11-15 取消项目层实收后那行代码连同明细表一起删除了；
        这条测试守住"统计页在任何未填实收的数据上都能跑完"。
        """
        self.db.create_record("2026-11-12", "单位刷卡", "甲公司", "张三",
                              [line("chest", 4700, 800), line("lab", 11300, 2600)],
                              operator="李刻勤")
        self.win.apply_stats_range(0)
        self.win.refresh_stats()            # 以前会抛

        self.assertGreater(self.win.stats_item_table.rowCount(), 0, "项目行要有内容")
        self.assertIn("实收合计", self.win.stats_summary.text())
        self.assertIn("折后", self.win.stats_item_total.text())

    # ---------- B ----------

    def test_append_mode_saves_edited_charge(self):
        """补录（追加）模式改行实收，必须落库。

        以前 `_save_appended_lines` 的 updated_items 和 `append_record_items`
        的 UPDATE 都不带 charge_cents，改的钱一分没进去、还不报错。
        """
        record_id = self.db.create_record(
            "2026-11-12", "单位刷卡", "甲公司", "张三",
            [line("chest", 4700, 800)], operator="李刻勤")

        # 王梦打开别人的账 → 追加模式：只能改自己录入的行，
        # 所以先追加一行（这行归王梦），再改它的实收。
        self.win.close()
        self.win = MainWindow(self.db, self.other)
        self.win._open_record(record_id)
        self.win.entry_lines.append({
            "code": "lab", "quantity": 1, "unit_price_cents": 11300,
            "final_amount_cents": 2600, "charge_cents": 11300,
            "created_by": "王梦",
        })
        self.win.refresh_entry_table()
        self.win.entry_dirty = True
        self.win.manual_save_record()

        lab = next(i for i in self.db.get_record(record_id)["items"]
                   if i["item_code"] == "lab")
        self.assertEqual(lab["created_by"], "王梦")

        # 再打开、把这一行的实收改低 → 走 updated_items
        self.win._open_record(record_id)
        target = next(x for x in self.win.entry_lines if x["code"] == "lab")
        target["charge_cents"] = 9000          # 113 改成 90
        self.win.refresh_entry_table()
        self.win.entry_dirty = True
        self.win.manual_save_record()

        items = self.db.get_record(record_id)["items"]
        lab = next(i for i in items if i["item_code"] == "lab")
        self.assertEqual(lab["charge_cents"], 9000, "改后的实收要写进库")
        self.assertEqual(line_charge_cents(lab), 9000)
        # 实收 = 胸片 47 + 化验改后的 90
        self.assertEqual(self.db.list_records()[0]["real_cents"], 4700 + 9000)

    # ---------- C ----------

    def test_deleting_all_package_lines_clears_package_price(self):
        """套餐项目删光后，打包价必须失效，否则少收钱。"""
        self.db.save_package("健康证", [{"code": "chest", "quantity": 1}], charge_cents=8000)
        package_id = self.db.get_packages()[0]["id"]

        self.win.new_record()
        self.win.date_edit.setDate(self.win.date_edit.date())
        self.win.channel_combo.setCurrentIndex(
            self.win.channel_combo.findData("单位刷卡"))
        self.win.unit_edit.setText("甲公司")
        self.win.name_edit.setText("张三")
        self.win._refresh_entry_packages()
        self.win.package_combo.setCurrentIndex(self.win.package_combo.findData(package_id))
        self.win.apply_package()

        self.assertEqual(self.win.entry_charge_cents, 8000)
        self.assertEqual(len(self.win.entry_lines), 1)

        # 删掉唯一的套餐行
        self.win.entry_table.selectRow(0)
        self.win.remove_entry_line()
        self.assertIsNone(self.win.entry_charge_cents, "套餐行没了，打包价要跟着清掉")

        # 手加两项，合计必须等于两项之和
        self.win.entry_lines = [line("lab", 11300, 2600), line("ecg", 2500, 300)]
        self.win.refresh_entry_table()
        self.assertEqual(self.win.entry_charge_total_cents(), 13800)
        self.assertEqual(self.win.entry_charge_cents, None)

    def test_cancel_package_button_keeps_lines(self):
        """「取消套餐」只清打包价，明细行保留（改成按单价结算）。"""
        self.db.save_package("健康证", [{"code": "chest", "quantity": 1}], charge_cents=8000)
        package_id = self.db.get_packages()[0]["id"]
        self.win.new_record()
        self.win.channel_combo.setCurrentIndex(
            self.win.channel_combo.findData("单位刷卡"))
        self.win.name_edit.setText("张三")
        self.win._refresh_entry_packages()
        self.win.package_combo.setCurrentIndex(self.win.package_combo.findData(package_id))
        self.win.apply_package()
        before = len(self.win.entry_lines)

        self.win._cancel_package()

        self.assertIsNone(self.win.entry_charge_cents)
        self.assertEqual(self.win.entry_package_name, "")
        self.assertEqual(len(self.win.entry_lines), before, "行要保留")
        self.assertFalse(any(x.get("from_package") for x in self.win.entry_lines))
        # 打包价取消后按明细单价：胸片 47
        self.assertEqual(self.win.entry_charge_total_cents(), 4700)

    def test_package_price_survives_save_when_lines_kept(self):
        """套餐行还在时，打包价不能被误清。"""
        self.db.save_package("健康证", [{"code": "chest", "quantity": 1}], charge_cents=8000)
        package_id = self.db.get_packages()[0]["id"]
        self.win.new_record()
        self.win.channel_combo.setCurrentIndex(
            self.win.channel_combo.findData("单位刷卡"))
        self.win.name_edit.setText("张三")
        self.win._refresh_entry_packages()
        self.win.package_combo.setCurrentIndex(self.win.package_combo.findData(package_id))
        self.win.apply_package()

        self.win.manual_save_record()
        record = self.db.list_records()[0]
        self.assertEqual(record["charge_cents"], 8000)
        self.assertEqual(record["real_cents"], 8000)

    # ---------- D ----------

    def test_append_keeps_second_line_of_same_item(self):
        """同一项目两行（彩超甲状腺 / 彩超腹部）补录时都要留下。"""
        target = self.db.create_record(
            "2026-11-12", "单位刷卡", "甲公司", "张三",
            [line("ultrasound", 35100, 9000)], operator="李刻勤")

        # 页面上准备两行同项目、不同价（模拟"彩超按部位"）
        pending = [
            {"code": "ultrasound", "quantity": 1, "unit_price_cents": 35100,
             "final_amount_cents": 9000},
            {"code": "ultrasound", "quantity": 1, "unit_price_cents": 28000,
             "final_amount_cents": 7000},
        ]
        ok = self.win._open_record(target, pending_lines=pending)
        self.assertTrue(ok)

        prices = sorted(x["unit_price_cents"] for x in self.win.entry_lines)
        self.assertEqual(prices, [28000, 35100], "不同价的两行都该进去")

    def test_append_still_blocks_exact_duplicate(self):
        """完全相同的行（项目/数量/单价/折后/实收都一样）仍然拦掉。"""
        target = self.db.create_record(
            "2026-11-12", "单位刷卡", "甲公司", "张三",
            [line("chest", 4700, 800)], operator="李刻勤")
        pending = [{"code": "chest", "quantity": 1, "unit_price_cents": 4700,
                    "final_amount_cents": 800}]
        self.win._open_record(target, pending_lines=pending)

        self.assertEqual(len(self.win.entry_lines), 1, "完全重复的不该加进来")


if __name__ == "__main__":
    unittest.main()
