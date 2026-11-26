# -*- coding: utf-8 -*-
"""2026-11-20 第三轮审查：冲销账只读、笔数口径、删套餐行无确认。

三处都来自"同一件事在两处待遇不一样"：

1. 负数实收一律拦死，把导入的冲销账（库里本来就是负数）也拦了，
   连改姓名都存不上；
2. 统计页项目表按**记录**算笔数，`stats_by_item`（自检用）按**明细行**算，
   同一单同项目两行时一个 1 一个 2；
3. 手动点「取消套餐」有金额确认，但"把套餐项目删光"同样会清打包价、
   同样改钱，却只在状态栏闪一句。
"""

import os
import tempfile
import unittest
from pathlib import Path

from ledger.database import Database

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def line(code="chest", price=4700, final=2000, charge=None, pkg=False):
    d = {"code": code, "quantity": 1, "unit_price_cents": price,
         "final_amount_cents": final, "from_package": pkg}
    if charge is not None:
        d["charge_cents"] = charge
    return d


class ReversalRecordTests(unittest.TestCase):
    """导入的红冲/退货账（实收、折后都是负）应该能正常维护，但不能改得更负。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "r.db")
        self.rid = self.db.create_record("2026-11-20", "禾连", "A", "冲销", [line()],
                                         operator="乙")
        # 模拟导入器直接写入的负数账
        with self.db.session() as conn:
            conn.execute("UPDATE records SET charge_cents=-5000, total_cents=-5000 WHERE id=?",
                         (self.rid,))
            conn.execute("UPDATE record_items SET charge_cents=-5000, final_amount_cents=-5000 "
                         "WHERE record_id=?", (self.rid,))

    def tearDown(self):
        self._temp.cleanup()

    def _items(self):
        return [dict(i, code=i["item_code"]) for i in self.db.get_record(self.rid)["items"]]

    def test_can_edit_name_of_reversal_record(self):
        """原样保存负数不该被拦——否则这条账在软件里是只读的。"""
        self.db.update_record(self.rid, "2026-11-20", "禾连", "A", "冲销改名",
                              self._items(), operator="乙", deleted_ids=[])
        rec = self.db.get_record(self.rid)
        self.assertEqual(rec["name"], "冲销改名")
        self.assertEqual(self.db.list_records()[0]["real_cents"], -5000,
                         "原值不能被动")

    def test_cannot_make_reversal_more_negative(self):
        items = self._items()
        items[0]["final_amount_cents"] = -9000
        with self.assertRaises(ValueError):
            self.db.update_record(self.rid, "2026-11-20", "禾连", "A", "冲销改名",
                                  items, operator="乙", deleted_ids=[])

    def test_new_negative_line_still_blocked(self):
        """正常账上新增一行负数仍要拦（只有"原值就是负数"才放行）。"""
        rid = self.db.create_record("2026-11-20", "禾连", "A", "正常", [line()], operator="乙")
        rec = self.db.get_record(rid)
        items = [dict(i, code=i["item_code"]) for i in rec["items"]]
        items.append({"code": "lab", "quantity": 1, "unit_price_cents": 11300,
                      "final_amount_cents": 0, "charge_cents": -3000})
        with self.assertRaises(ValueError):
            self.db.update_record(rid, "2026-11-20", "禾连", "A", "正常", items,
                                  operator="乙", deleted_ids=[], allow_loss=True)


class ItemCountAgreementTests(unittest.TestCase):
    """统计页与自检的"笔数"必须同口径（都按记录数，不按明细行数）。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "c.db")
        self.db.create_record("2026-11-20", "禾连", "A", "两行",
                              [line("ultrasound", 35100, 9000),
                               line("ultrasound", 28000, 7000)], operator="乙")

    def tearDown(self):
        self._temp.cleanup()

    def test_same_item_two_rows_counts_once(self):
        st = self.db.stats_charge_overview("2026-11-20", "2026-11-20")
        page = next(x for x in st["items"] if x["item_code"] == "ultrasound")
        self_check = next(x for x in self.db.stats_by_item("2026-11-20", "2026-11-20")
                          if x["item_code"] == "ultrasound")
        self.assertEqual(page["record_count"], 1, "统计页按记录算")
        self.assertEqual(self_check["record_count"], page["record_count"],
                         "自检的笔数要和统计页一致")
        self.assertEqual(self_check["total_quantity"], 2, "数量仍按行累加")


class RemoveLastPackageLineTests(unittest.TestCase):
    """删掉最后一行套餐内明细会清打包价、改实收，必须像「取消套餐」那样先问。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        import app as appmod
        cls.app = QApplication.instance() or QApplication([])
        if not cls.app.styleSheet():
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "p.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        self.user = self.db.verify_user("李刻勤", "1234")
        self.rid = self.db.create_record(
            "2026-11-20", "单位刷卡", "", "张三",
            [line("chest", 4700, 800, pkg=True), line("lab", 11300, 3390, pkg=True)],
            operator="李刻勤", charge_cents=8000)

    def tearDown(self):
        self._temp.cleanup()

    def _window(self):
        from ledger.main_window import MainWindow
        win = MainWindow(self.db, self.user)
        win._open_record(self.rid)
        win.refresh_entry_table()
        return win

    def test_deleting_one_of_two_package_lines_asks_nothing(self):
        from unittest import mock

        from PySide6.QtWidgets import QMessageBox
        win = self._window()
        with mock.patch.object(QMessageBox, "question") as q:
            win.entry_table.selectRow(0)
            win.remove_entry_line()
            self.assertEqual(q.call_count, 0, "还有一行套餐内，不该问")
        self.assertEqual(len(win.entry_lines), 1)
        self.assertEqual(win.entry_charge_cents, 8000, "打包价不该被清")
        win.close()

    def test_deleting_last_package_line_asks_and_can_cancel(self):
        from unittest import mock

        from PySide6.QtWidgets import QMessageBox
        win = self._window()
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            win.entry_table.selectRow(0)
            win.remove_entry_line()
        win.entry_table.selectRow(0)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No) as q:
            win.remove_entry_line()
            self.assertEqual(q.call_count, 1, "删最后一个套餐项目必须先问")
            self.assertIn("¥80.00", q.call_args[0][2], "要说清打包价是多少")
        self.assertEqual(len(win.entry_lines), 1, "选「否」不该删")
        self.assertEqual(win.entry_charge_cents, 8000)
        win.close()

    def test_confirming_actually_clears_package(self):
        from unittest import mock

        from PySide6.QtWidgets import QMessageBox
        win = self._window()
        win.entry_table.selectRow(0)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            win.remove_entry_line()
        win.entry_table.selectRow(0)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            win.remove_entry_line()
        self.assertEqual(len(win.entry_lines), 0)
        self.assertIsNone(win.entry_charge_cents, "确认后打包价要清掉")
        win.close()


class ChargeLineSelfCheckTests(unittest.TestCase):
    """自检必须有独立的实收线：折后对得上不代表实收对得上。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "c.db")
        # 四种形态各一条：普通 / 套餐打包价 / 行实收低于定价 / 无明细
        self.db.create_record("2026-11-20", "禾连", "A", "普通",
                              [line("chest", 4700, 2000)], operator="乙")
        self.db.create_record("2026-11-20", "单位刷卡", "", "套餐",
                              [line("chest", 4700, 800), line("lab", 11300, 3390)],
                              operator="乙", charge_cents=8000)
        self.db.create_record("2026-11-20", "钱条", "C", "打折",
                              [line("chest", 4700, 1000, charge=3000)], operator="乙")
        with self.db.session() as conn:
            conn.execute(
                "INSERT INTO records(record_date, channel, unit, name, total_cents, "
                "charge_cents, package_name, created_at, updated_at, created_by, updated_by) "
                "VALUES ('2026-11-20','禾连','A','无明细',4700,4700,'',?,?,'乙','乙')",
                ("2026-11-20T10:00:00", "2026-11-20T10:00:00"))

    def tearDown(self):
        self._temp.cleanup()

    def test_four_charge_totals_agree(self):
        from ledger.books import check_books
        book = check_books(self.db, "2026-11-20", "2026-11-20")
        # 4700 + 8000 + 3000 + 4700 = 20400
        self.assertEqual(book.book_charge_cents, 20400, "账面实收（逐单重算）")
        self.assertEqual(book.page_charge_cents, book.book_charge_cents, "查询页")
        self.assertEqual(book.stats_charge_cents, book.book_charge_cents, "统计页")
        self.assertEqual(book.month_charge_cents, book.book_charge_cents, "按月")
        codes = [f.code for f in book.findings]
        for code in ("CHARGE_PAGE_MISMATCH", "CHARGE_STATS_MISMATCH",
                     "CHARGE_MONTH_MISMATCH"):
            self.assertNotIn(code, codes, f"{code} 不该出现")

    def test_charge_totals_are_separate_from_final(self):
        """两组数是两件事，不能混着显示。"""
        from ledger.books import check_books
        book = check_books(self.db, "2026-11-20", "2026-11-20")
        final_labels = [x[0] for x in book.totals()]
        charge_labels = [x[0] for x in book.charge_totals()]
        self.assertIn("账面合计（记录合计之和）", final_labels)
        self.assertIn("账面实收（库里逐单重算）", charge_labels)
        self.assertNotIn("账面实收（库里逐单重算）", final_labels)


class ReversalSpinDisplayTests(unittest.TestCase):
    """冲销账的负数要能显示出来，新建一笔时下限要复位。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        import app as appmod
        cls.app = QApplication.instance() or QApplication([])
        if not cls.app.styleSheet():
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "s.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        self.user = self.db.verify_user("李刻勤", "1234")
        self.rid = self.db.create_record("2026-11-20", "禾连", "A", "冲销",
                                         [line()], operator="李刻勤")
        with self.db.session() as conn:
            conn.execute("UPDATE records SET charge_cents=-5000, total_cents=-5000 WHERE id=?",
                         (self.rid,))
            conn.execute("UPDATE record_items SET charge_cents=-5000, final_amount_cents=-5000 "
                         "WHERE record_id=?", (self.rid,))

    def tearDown(self):
        self._temp.cleanup()

    def _window(self):
        from ledger.main_window import MainWindow
        win = MainWindow(self.db, self.user)
        win._open_record(self.rid)
        win.refresh_entry_table()
        win.entry_table.selectRow(0)
        win.load_selected_entry_line()
        return win

    def test_negative_is_displayed_not_clamped(self):
        win = self._window()
        self.assertAlmostEqual(win.charge_spin.value(), -50.0, places=2,
                               msg="实收输入框不能把 -50 压成 0")
        self.assertAlmostEqual(win.final_spin.value(), -50.0, places=2,
                               msg="折后输入框同样要显示真实负数")
        win.close()

    def test_new_record_resets_to_non_negative(self):
        win = self._window()
        win.new_record()
        self.assertEqual(win.charge_spin.minimum(), 0.0, "新建一笔不能输负数")
        self.assertEqual(win.final_spin.minimum(), 0.0)
        win.close()


if __name__ == "__main__":
    unittest.main()
