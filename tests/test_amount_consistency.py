# -*- coding: utf-8 -*-
"""导出、查询页、统计页、账目自检必须是同一个数。

前台的原话：「导出的 Excel 账单一定要和软件上记的对得上，不然跟财务报账
会产生错账，直接给科室带来经济损失」。所以这里不是抽查，而是把同一批账
在四条出口上逐一比对：

    查询页「实收」 == 导出「金额」列 == 统计页「实收合计」 == 账目自检逐笔金额
    且 Σ 各记录实收 == Σ 项目分摊 == Σ 按月 == 总计

外加三条容易漏的边界（都是 1.13.4 之后仍然会咬人的）：
  · 导入式记录（金额列有值、明细没标来源）再补录，钱要加上；
  · 登记页「更新选中行」改套餐行，不能把这行踢出套餐价（合计条会乱跳）；
  · 补录时搬过去的套餐行，不能被目标记录的打包价吞掉（白送一项）。
"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

import app as appmod
from ledger.constants import EXPORT_LAYOUT
from ledger.database import Database
from ledger.exporter import export_excel, export_stats_excel
from ledger.importer import import_workbook


def _line(code, price, final=0, pkg=None, quantity=1):
    data = {"code": code, "quantity": quantity, "unit_price_cents": price,
            "final_amount_cents": final}
    if pkg is not None:
        data["from_package"] = pkg
    return data


def _seed(db):
    """四种账型，覆盖实收的全部三个分支。返回 {记录名: 记录 id}。"""
    ids = {}
    # 1) 没有打包价：实收 = 明细单价合计
    ids["散单"] = db.create_record(
        "2026-11-10", "单位刷卡", "单位A", "散单",
        [_line("chest", 4700, 800), _line("lab", 11300, 2600)], operator="李刻勤")
    # 2) 套餐 80（套餐行算在价内）+ 套餐外心电 25
    package_record = db.create_record(
        "2026-11-10", "单位刷卡", "单位B", "套餐加项",
        [_line("chest", 4700, 800, pkg=True), _line("lab", 11300, 2600, pkg=True)],
        operator="李刻勤", charge_cents=8000, package_name="健康证")
    db.append_record_items(
        package_record, new_items=[_line("ecg", 2500, 200)],
        actor={"id": 1, "name": "李刻勤", "is_admin": True})
    ids["套餐加项"] = package_record
    # 3) 套餐行标价全是 0（普检按人数记）
    ids["普检套餐"] = db.create_record(
        "2026-11-11", "单位刷卡", "单位C", "普检套餐",
        [_line("general", 0, 0, pkg=True)], operator="李刻勤",
        charge_cents=8000, package_name="入职体检")
    # 4) 单价除不尽，检验分摊余数不会丢分
    ids["除不尽"] = db.create_record(
        "2026-11-11", "单位刷卡", "单位D", "除不尽",
        [_line("chest", 3333, 100), _line("lab", 3334, 100)], operator="李刻勤")
    return ids


def _read_exported_amounts(path):
    """读回导出的「金额」列与各项目「折后」列合计。"""
    workbook = load_workbook(path, data_only=True)
    rows = []
    try:
        for sheet in workbook.worksheets:
            for index in range(2, sheet.max_row + 1):
                day = sheet.cell(index, 1).value
                if day is None:
                    continue
                amount = int(round(float(sheet.cell(index, 4).value or 0) * 100))
                final_sum = 0
                for _code, (_orig, second, _mode) in EXPORT_LAYOUT.items():
                    if second is None:
                        continue
                    final_sum += int(round(float(sheet.cell(index, second).value or 0) * 100))
                rows.append({
                    "channel": sheet.title,
                    "date": day.isoformat() if hasattr(day, "isoformat") else str(day),
                    "unit": sheet.cell(index, 2).value or "",
                    "name": sheet.cell(index, 3).value or "",
                    "amount_cents": amount,
                    "final_cents": final_sum,
                })
    finally:
        workbook.close()
    return rows


class ExportMatchesSoftwareTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.db = Database(self.root / "consistency.db")
        self.ids = _seed(self.db)

    def tearDown(self):
        self._temp.cleanup()

    def _records(self):
        return {record["name"]: record for record in self.db.list_records()}

    def test_export_amount_equals_query_page(self):
        """导出「金额」列 == 查询页「实收」，逐条相等（这是财务对账的前提）。"""
        path = self.root / "ledger.xlsx"
        export_excel(self.db, path)
        exported = {row["name"]: row for row in _read_exported_amounts(path)}
        records = self._records()
        self.assertEqual(set(exported), set(records), "导出的记录条数/姓名要和库里一致")
        for name, record in records.items():
            self.assertEqual(
                exported[name]["amount_cents"], record["real_cents"],
                "「%s」导出金额 %d 分 ≠ 软件实收 %d 分" % (
                    name, exported[name]["amount_cents"], record["real_cents"]))

    def test_expected_amounts(self):
        """三个分支的数值本身也要对，否则两边一起错也能"对上"。"""
        records = self._records()
        self.assertEqual(records["散单"]["real_cents"], 16000)
        self.assertEqual(records["套餐加项"]["real_cents"], 8000 + 2500)
        self.assertEqual(records["普检套餐"]["real_cents"], 8000)
        self.assertEqual(records["除不尽"]["real_cents"], 6667)

    def test_export_final_columns_match_record_total(self):
        """各项目「折后」列加起来 == 软件的折后合计（普检列是人数，不参与）。"""
        path = self.root / "final.xlsx"
        export_excel(self.db, path)
        exported = {row["name"]: row for row in _read_exported_amounts(path)}
        for name, record in self._records().items():
            self.assertEqual(
                exported[name]["final_cents"], record["total_cents"],
                "「%s」导出折后合计与软件不一致" % name)

    def test_query_page_shows_the_same_number(self):
        """界面上那一列（查询表格 + 底部合计）与数据层一致。"""
        from PySide6.QtWidgets import QApplication

        from ledger.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        if app.styleSheet() != appmod.STYLE:
            app.setStyle("Fusion")
            appmod.configure_font(app)
            app.setStyleSheet(appmod.STYLE)
        self.db.create_user("李刻勤", "1234", is_admin=True)
        window = MainWindow(self.db, self.db.verify_user("李刻勤", "1234"))
        try:
            window.refresh_records()
            shown = {}
            for row in range(window.query_table.rowCount()):
                name = window.query_table.item(row, 4).text()
                text = window.query_table.item(row, 6).text()
                shown[name] = int(round(float(text.replace("¥", "").replace(",", "")) * 100))
            for name, record in self._records().items():
                self.assertEqual(shown[name], record["real_cents"], "查询页「%s」不一致" % name)
            total = sum(r["real_cents"] for r in self._records().values())
            self.assertIn("¥%s" % format(total / 100, ",.2f"), window.query_summary.text())
        finally:
            for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
                timer = getattr(window, attr, None)
                if timer is not None:
                    timer.stop()
            window.close()

    def test_stats_three_views_and_total_agree(self):
        """统计页：按月实收 == 总计实收 == 查询页实收之和；项目折后加总 == 总计折后。

        2026-11-15 起项目层不再分摊实收（分摊出的是"化验 77.94"这种非真实收入），
        所以恒等式从"三视图实收全等"变成"实收看按月、折后看项目"。
        """
        overview = self.db.stats_charge_overview()
        by_records = sum(r["real_cents"] for r in self.db.list_records())
        totals = overview["totals"]["charge_cents"]
        self.assertEqual(totals, by_records)
        self.assertEqual(sum(x["charge_cents"] for x in overview["months"]), totals)
        self.assertEqual(sum(x["final_cents"] for x in overview["items"]),
                         overview["totals"]["final_cents"])

    def test_stats_export_equals_stats_page(self):
        path = self.root / "stats.xlsx"
        export_stats_excel(self.db, path)
        overview = self.db.stats_charge_overview()
        workbook = load_workbook(path, data_only=True)
        try:
            items = workbook["各项目汇总"]
            total_row = items.max_row
            # 项目汇总第 4 列是折后（实收不再进项目层）
            self.assertAlmostEqual(items.cell(total_row, 4).value,
                                   overview["totals"]["final_cents"] / 100, places=2)
            months = workbook["按月汇总"]
            self.assertAlmostEqual(months.cell(months.max_row, 3).value,
                                   overview["totals"]["charge_cents"] / 100, places=2)
            # 2026-11-15 起不再导出「项目明细」：项目层的分摊实收不是真实收入
            self.assertEqual(workbook.sheetnames, ["各项目汇总", "按月汇总"])
        finally:
            workbook.close()

    def test_export_then_import_keeps_amounts(self):
        """导出→导入→再查询：每条账的实收一分不差（对账文件可反复流转）。"""
        path = self.root / "roundtrip.xlsx"
        export_excel(self.db, path)
        other = Database(self.root / "again.db")
        reports, _skipped = import_workbook(other, path, operator="李刻勤")
        self.assertEqual(sum(r.rows_imported for r in reports), len(self.ids))

        before = {name: r["real_cents"] for name, r in self._records().items()}
        after = {r["name"]: r["real_cents"] for r in other.list_records()}
        self.assertEqual(before, after, "导出再导入后实收漂移了")

    def test_imported_record_still_takes_extra_items(self):
        """导入进来的账（有金额）以后补录项目，实收要跟着涨。

        导入时金额列就是这一行的实收，明细都得标成"已含在金额里"；
        漏标的话，以后补录的钱会一直加不上去，导出与软件就对不上。
        """
        path = self.root / "imported.xlsx"
        export_excel(self.db, path)
        other = Database(self.root / "imported.db")
        import_workbook(other, path, operator="李刻勤")

        target = next(r for r in other.list_records() if r["name"] == "套餐加项")
        self.assertEqual(target["real_cents"], 10500)
        other.append_record_items(
            target["id"], new_items=[_line("mri", 45400, 4540)],
            actor={"id": 1, "name": "李刻勤", "is_admin": True})
        after = next(r for r in other.list_records() if r["id"] == target["id"])
        self.assertEqual(after["real_cents"], 10500 + 45400, "导入的账补录后钱没加上")


class EntryPageChargeTests(unittest.TestCase):
    """登记页合计条：改套餐行不能把合计跳错，补录不能把套餐行白送。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        from PySide6.QtWidgets import QApplication  # noqa: F401  (确保已初始化)
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "entry.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        self.user = self.db.verify_user("李刻勤", "1234")
        from ledger.main_window import MainWindow
        self.win = MainWindow(self.db, self.user)

    def tearDown(self):
        for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
            timer = getattr(self.win, attr, None)
            if timer is not None:
                timer.stop()
        self.win.close()
        self._temp.cleanup()

    def _package_record(self):
        return self.db.create_record(
            "2026-11-10", "单位刷卡", "单位", "甲",
            [_line("chest", 4700, 800, pkg=True), _line("lab", 11300, 2600, pkg=True)],
            operator="李刻勤", charge_cents=8000, package_name="健康证")

    def test_editing_package_line_keeps_charge(self):
        rid = self._package_record()
        self.win._open_record(rid)
        self.win.entry_table.selectRow(0)
        self.win.load_selected_entry_line()
        self.win.quantity_spin.setValue(2)
        self.win.update_entry_line()

        self.assertTrue(self.win.entry_lines[0].get("from_package"),
                        "改数量后这行仍属于套餐")
        self.assertEqual(self.win.entry_charge_total_cents(), 8000,
                         "合计条不能把套餐行的单价再算一遍")

        self.win._save_record_now()
        record = next(r for r in self.db.list_records() if r["id"] == rid)
        self.assertEqual(record["real_cents"], 8000, "库里也只是打包价")

    def test_append_does_not_swallow_package_line(self):
        target = self.db.create_record(
            "2026-11-10", "单位刷卡", "单位", "乙",
            [_line("chest", 4700, 800, pkg=True)],
            operator="李刻勤", charge_cents=8000, package_name="健康证")
        # 页面上是另一个人的套餐行（心电图打包 25），补录到目标账上
        self.win._open_record(target, pending_lines=[_line("ecg", 2500, 200, pkg=True)])
        self.win.entry_dirty = True
        self.win._save_record_now()

        record = next(r for r in self.db.list_records() if r["id"] == target)
        self.assertEqual(record["real_cents"], 8000 + 2500,
                         "补录过来的项目按单价另收，不能被目标打包价吞掉")
        carried = next(line for line in self.db.get_record(target)["items"]
                       if line["item_code"] == "ecg")
        self.assertEqual(carried["from_package"], 0)

    def test_entry_total_matches_saved_record(self):
        """登记页显示多少，存下去就是多少（这是"软件上记的"那一侧）。"""
        rid = self._package_record()
        self.win._open_record(rid)
        self.win.entry_lines.append(_line("ultrasound", 35100, 3510))
        self.win.refresh_entry_table()
        shown = self.win.entry_charge_total_cents()
        self.win._save_record_now()
        record = next(r for r in self.db.list_records() if r["id"] == rid)
        self.assertEqual(shown, record["real_cents"])
        self.assertEqual(shown, 8000 + 35100)


if __name__ == "__main__":
    unittest.main()
