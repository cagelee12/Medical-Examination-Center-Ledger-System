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

from ledger.database import Database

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
