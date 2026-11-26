# -*- coding: utf-8 -*-
"""2026-11-19 两个问题的回归。

问题 1：查询页按「台账类型」筛选会漏账
  · 根因之一：`channel` 用精确匹配，历史/导入数据的类型名带首尾空格或为空时，
    这类账在按类型筛选时会凭空消失（用户看到的是"明明有这条，选了类型就查不到"）。
  · 修复：查询页 / 导出 / 统计页三处统一 `TRIM(COALESCE(channel,''))=?`。

问题 2：套餐对话框每行的「项目」下拉太长，没有搜索
  · 修复：对话框加「搜索项目名称」框，按关键字过滤各行下拉的**可选项**，
    但每行已选中的项目始终保留——搜索只负责找得快，不能改已经填好的内容。
"""

import os
import tempfile
import unittest
from pathlib import Path

from ledger.database import Database, normalize_channel

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def line(code="chest"):
    return {"code": code, "quantity": 1, "unit_price_cents": 4700,
            "final_amount_cents": 800}


class ChannelFilterTests(unittest.TestCase):
    """类型名带空格/为空时，选该类型仍要查得到。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "q.db")
        self.ids = []
        for name in ("正常1", "正常2", "带空格", "空类型", "别的类型"):
            channel = "钱条" if name == "别的类型" else "下午前台"
            self.ids.append(self.db.create_record(
                "2026-11-19", channel, "A", name, [line()], operator="李刻勤"))
        # 模拟历史/导入数据：一条带尾随空格，一条整条为空
        with self.db.session() as conn:
            conn.execute("UPDATE records SET channel='下午前台 ' WHERE id=?",
                         (self.ids[2],))
            conn.execute("UPDATE records SET channel='' WHERE id=?",
                         (self.ids[3],))

    def tearDown(self):
        self._temp.cleanup()

    def _names(self, rows):
        return sorted(r["name"] for r in rows)

    def test_trailing_space_record_is_found(self):
        rows = self.db.list_records(channel="下午前台",
                                    start_date="2026-11-19", end_date="2026-11-19")
        self.assertEqual(set(self._names(rows)), {"正常1", "正常2", "带空格"},
                         "带尾随空格的类型名要能按类型查到")

    def test_empty_channel_is_not_counted_as_any_type(self):
        """整条为空的归属不明，不能被任何类型"认领"。"""
        rows = self.db.list_records(channel="下午前台")
        self.assertNotIn("空类型", self._names(rows))

    def test_other_channel_not_pulled_in(self):
        rows = self.db.list_records(channel="下午前台")
        self.assertNotIn("别的类型", self._names(rows))

    def test_date_range_still_limits(self):
        rows = self.db.list_records(channel="下午前台",
                                    start_date="2026-11-20", end_date="2026-11-20")
        self.assertEqual(rows, [], "换一天就该查不到")

    def test_stats_and_export_use_same_rule(self):
        """统计页与导出必须和查询页同口径，否则对账对不上。"""
        query = len(self.db.list_records(channel="下午前台",
                                         start_date="2026-11-19", end_date="2026-11-19"))
        stats = self.db.stats_charge_overview(
            "2026-11-19", "2026-11-19", "下午前台")["totals"]["record_count"]
        export = len(self.db.get_records_with_items(
            channel="下午前台", start_date="2026-11-19", end_date="2026-11-19"))
        self.assertEqual(query, 3)
        self.assertEqual(stats, query, "统计页笔数要和查询页一致")
        self.assertEqual(export, query, "导出取数要和查询页一致")

    def test_all_records_still_visible_without_channel(self):
        rows = self.db.list_records(start_date="2026-11-19", end_date="2026-11-19")
        self.assertEqual(len(rows), 5, "不选类型时全部都要在")


class ChannelNormalizeTests(unittest.TestCase):
    """类型名入库归一化 + 历史脏值洗白（SQLite 的 TRIM 只去半角空格）。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "n.db")

    def tearDown(self):
        self._temp.cleanup()

    def _row(self, rid):
        with self.db.session() as conn:
            return conn.execute("SELECT channel FROM records WHERE id=?", (rid,)).fetchone()[0]

    def _make(self, name, channel="下午前台"):
        return self.db.create_record("2026-11-19", channel, "A", name, [line()],
                                     operator="李刻勤")

    def test_normalize_strips_all_whitespace(self):
        cases = {
            "下午前台 ": "下午前台",
            " 下午前台": "下午前台",
            "\t下午前台\t": "下午前台",
            "\u3000下午前台\u3000": "下午前台",   # 全角空格
            "": "",
        }
        for raw, want in cases.items():
            self.assertEqual(normalize_channel(raw), want, f"{raw!r} 归一化不对")
        self.assertEqual(normalize_channel(None), "")

    def test_new_record_is_stored_clean(self):
        rid = self._make("新录入", "下午前台\u3000")
        self.assertEqual(self._row(rid), "下午前台", "入库就该是干净的")

    def test_clean_history_including_tab_and_fullwidth(self):
        """洗过之后，Tab / 全角空格的历史账也能按类型查到。"""
        ids = [self._make(n) for n in ("尾空格", "Tab", "全角")]
        with self.db.session() as conn:
            conn.execute("UPDATE records SET channel='下午前台 ' WHERE id=?", (ids[0],))
            conn.execute("UPDATE records SET channel='\t下午前台' WHERE id=?", (ids[1],))
            conn.execute("UPDATE records SET channel='\u3000下午前台\u3000' WHERE id=?", (ids[2],))
        self.assertEqual(self.db._clean_channel_whitespace(), 3)
        got = sorted(r["name"] for r in self.db.list_records(channel="下午前台"))
        self.assertEqual(got, ["Tab", "全角", "尾空格"])

    def test_clean_is_idempotent(self):
        self._make("干净")
        self.assertEqual(self.db._clean_channel_whitespace(), 0)

    def test_clean_only_strips_never_renames(self):
        rid = self._make("x")
        with self.db.session() as conn:
            conn.execute("UPDATE records SET channel='钱条 ' WHERE id=?", (rid,))
        self.db._clean_channel_whitespace()
        self.assertEqual(self._row(rid), "钱条", "只去空白，不许改名字")


class PackageSearchEdgeTests(unittest.TestCase):
    """套餐搜索的两个边界：空行不能自己选中项目、搜索框回车不能保存。"""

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
        self.db = Database(Path(self._temp.name) / "e.db")
        from ledger.main_window import PackageDialog
        self._dialog = PackageDialog

    def tearDown(self):
        self._temp.cleanup()

    def test_empty_row_stays_empty_after_clearing_search(self):
        """零命中时加的行，清空搜索后不能自动变成第一个项目。"""
        dlg = self._dialog(self.db, None, None)
        dlg.item_search.setText("zzz")
        dlg._add_row()
        row = dlg.rows[-1]
        self.assertIsNone(row["combo"].currentData())
        dlg.item_search.setText("")
        self.assertIsNone(row["combo"].currentData(),
                          "空行必须保持空，不能被自动选中「普检」")
        self.assertEqual(row["price"].text(), "")
        dlg.close()

    def test_enter_in_search_does_not_save(self):
        """搜索框里按回车只过滤，不触发默认按钮「保存套餐」。"""
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        dlg = self._dialog(self.db, None, None)
        dlg.name_edit.setText("回车测试")
        dlg._add_row()
        dlg.item_search.setText("彩超")
        dlg.show()
        QTest.keyClick(dlg.item_search, Qt.Key_Return)
        self.app.processEvents()
        self.assertIsNone(dlg.result, "搜索框回车不该保存")
        self.assertTrue(dlg.isVisible(), "对话框不该被关掉")
        dlg.close()

    def test_enter_elsewhere_still_saves(self):
        """其他输入框回车仍可保存（不改变原有习惯）。"""
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        dlg = self._dialog(self.db, None, None)
        dlg.name_edit.setText("正常保存")
        dlg._add_row()
        dlg.show()
        QTest.keyClick(dlg.name_edit, Qt.Key_Return)
        self.app.processEvents()
        self.assertIsNotNone(dlg.result, "名称框回车应当照常保存")
        dlg.close()


class ExportDirtyChannelTests(unittest.TestCase):
    """导出：空类型归「未分类」且要有表头，不能多出一张空白的 Sheet 表。"""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "e.db")

    def tearDown(self):
        self._temp.cleanup()

    def _export(self):
        from openpyxl import load_workbook

        from ledger.exporter import export_excel
        rid = self.db.create_record("2026-11-19", "钱条", "B", "空类型",
                                    [line()], operator="李刻勤")
        self.db.create_record("2026-11-19", "单位刷卡", "A", "正常",
                              [line()], operator="李刻勤")
        with self.db.session() as conn:
            conn.execute("UPDATE records SET channel='' WHERE id=?", (rid,))
        out = Path(self._temp.name) / "x.xlsx"
        export_excel(self.db, out)
        wb = load_workbook(out)
        try:
            return wb.sheetnames, {
                name: (wb[name].cell(1, 1).value, wb[name].cell(2, 1).value)
                for name in wb.sheetnames
            }
        finally:
            wb.close()

    def test_no_blank_sheet_bucket(self):
        names, _ = self._export()
        self.assertNotIn("Sheet", names, "不能出现 openpyxl 自动改名的空白 Sheet 表")
        self.assertIn("未分类", names, "空类型应归到「未分类」")

    def test_uncategorized_has_header(self):
        _, rows = self._export()
        header, first_data = rows["未分类"]
        self.assertEqual(header, "日期", "「未分类」表必须有表头")
        self.assertIsNotNone(first_data, "数据要从第 2 行开始，不能顶到表头")

    def test_normal_sheet_unchanged(self):
        _, rows = self._export()
        self.assertEqual(rows["单位刷卡"][0], "日期")
        self.assertIsNotNone(rows["单位刷卡"][1])


class DirtyChannelDictTests(unittest.TestCase):
    """类型字典里残留空格时：录入不报错、导出不多出脏名表。

    字典本身不物理改名（改名字要担心撞唯一约束），只让各处匹配容错。
    """

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "d.db")
        self.db.add_channel("周末团检")
        with self.db.session() as conn:
            conn.execute("UPDATE channels SET name='周末团检 ' WHERE name='周末团检'")

    def tearDown(self):
        self._temp.cleanup()

    def test_can_record_with_dirty_dict_name(self):
        rid = self.db.create_record("2026-11-19", "周末团检", "A", "测试",
                                    [line()], operator="李刻勤")
        self.assertEqual(self.db.get_record(rid)["channel"], "周末团检",
                         "入库的类型名要是干净的")

    def test_export_has_no_dirty_sheet(self):
        from openpyxl import load_workbook

        from ledger.exporter import export_excel
        self.db.create_record("2026-11-19", "周末团检", "A", "测试",
                              [line()], operator="李刻勤")
        out = Path(self._temp.name) / "x.xlsx"
        export_excel(self.db, out)
        wb = load_workbook(out)
        try:
            names = wb.sheetnames
            self.assertEqual([n for n in names if n != n.strip()], [],
                             "不能出现带空格的表名")
            self.assertIn("周末团检", names)
            self.assertNotIn("周末团检 ", names)
        finally:
            wb.close()


class ImportDirtySheetNameTests(unittest.TestCase):
    """导入：工作表名带尾随空格时不能被判成「未知工作表」丢掉。"""

    def test_sheet_name_with_space_is_imported_clean(self):
        import openpyxl

        from ledger.importer import import_workbook
        tmp = Path(tempfile.mkdtemp())
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "下午前台 "
        ws.cell(1, 1, "日期")
        ws.cell(1, 2, "姓名")
        ws.cell(1, 3, "胸片")
        ws.cell(2, 1, "2026-11-19")
        ws.cell(2, 2, "测试")
        ws.cell(2, 3, 47)
        src = tmp / "s.xlsx"
        wb.save(src)
        wb.close()

        db = Database(tmp / "i.db")
        _reports, skipped = import_workbook(db, src, year=2026)
        self.assertEqual(skipped, [], "带空格的工作表不该被判未知")
        rows = db.list_records()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["channel"], "下午前台", "入库的类型名要是干净的")


class PackageItemSearchTests(unittest.TestCase):
    """套餐对话框的项目搜索：只过滤可选项，不动已选内容。"""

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
        self.db = Database(Path(self._temp.name) / "pkg.db")
        self.pid = self.db.save_package(
            "测试套餐", [{"code": "chest", "quantity": 1},
                        {"code": "lab", "quantity": 2}], charge_cents=8000)

    def tearDown(self):
        self._temp.cleanup()

    def _dialog(self):
        from ledger.main_window import PackageDialog
        return PackageDialog(self.db, None, self.db.get_package(self.pid))

    def test_search_filters_options(self):
        dlg = self._dialog()
        before = dlg.rows[0]["combo"].count()
        dlg.item_search.setText("彩超")
        after = dlg.rows[0]["combo"].count()
        self.assertLess(after, before, "输入关键字后可选项目应变少")
        self.assertGreater(after, 0)
        dlg.close()

    def test_selected_item_survives_filtering(self):
        """已选项即使不匹配关键字，也不能被过滤掉（否则保存会改项目）。"""
        dlg = self._dialog()
        dlg.item_search.setText("HPV")     # 与「胸片」完全无关
        self.assertEqual(dlg.rows[0]["combo"].currentData(), "chest")
        self.assertEqual(dlg.rows[1]["combo"].currentData(), "lab")
        dlg.close()

    def test_clearing_search_restores_all(self):
        dlg = self._dialog()
        full = dlg.rows[0]["combo"].count()
        dlg.item_search.setText("彩超")
        dlg.item_search.setText("")
        self.assertEqual(dlg.rows[0]["combo"].count(), full)
        dlg.close()

    def test_save_keeps_original_items(self):
        dlg = self._dialog()
        dlg.item_search.setText("彩超")
        dlg.name_edit.setText("测试套餐")
        dlg._on_accept()
        got = [(x["code"], x["quantity"]) for x in dlg.result["items"]]
        self.assertEqual(got, [("chest", 1), ("lab", 2)],
                         "搜索状态下保存，项目不能被改掉")
        dlg.close()

    def test_disabled_item_still_shown_when_selected(self):
        """编辑旧套餐时，已被停用的项目要能回显，不能被搜索/过滤吞掉。"""
        from ledger.main_window import PackageDialog
        self.db.set_item_enabled("lab", False)
        pid = self.db.save_package("含停用项", [{"code": "chest"}, {"code": "lab"}])
        dlg = PackageDialog(self.db, None, self.db.get_package(pid))
        codes = [row["combo"].currentData() for row in dlg.rows]
        self.assertIn("lab", codes, "停用项目在编辑时要能显示")
        dlg.item_search.setText("彩超")
        self.assertEqual(dlg.rows[1]["combo"].currentData(), "lab",
                         "搜索时已选中的停用项目仍要保留")
        dlg.close()


if __name__ == "__main__":
    unittest.main()
