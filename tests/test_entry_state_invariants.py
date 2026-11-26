# -*- coding: utf-8 -*-
"""录入页状态的不变量检查：任何操作之后，界面状态都不能和库对不上。

昨天修的三个 bug 都属于同一类——**某个方法改了状态，忘了同步另一处**：

- `update_entry_line` 重建行时丢了 id / from_package
- 编辑保存后没回填行 id → 连点保存多插行
- 补录搬行时没清 from_package → 旧项目被吞进打包价

金额口径已经收敛成 `charge_from_lines` 一处（有对拍测试守着），
但录入页还有 11 个字段靠各方法自觉维护。这个文件把它们变成可断言的不变量：

    ① 每一行的 id 要么为空（还没入库），要么必须属于当前记录
    ② 待删除的 id 必须属于当前记录
    ③ 有 id 的行数量不得超过库里实际的明细行数

违反任何一条，都会在用户手里变成"账目翻倍""带出旧项目""保存不了"。
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

import app as appmod
from ledger.database import Database
from ledger.main_window import MainWindow


def line(code, price, final, package=False):
    data = {"code": code, "quantity": 1, "unit_price_cents": price,
            "final_amount_cents": final}
    if package:
        data["from_package"] = True
    return data


def state_problems(window):
    """返回状态不一致的问题清单，空列表 = 一致。"""
    problems = []
    current = window.current_record_id
    own_ids = set()
    if current is not None:
        try:
            own_ids = {row["id"] for row in window.db.get_record(current)["items"]}
        except ValueError:
            problems.append(f"current_record_id={current} 指向的记录不存在")

    for index, item in enumerate(window.entry_lines, start=1):
        line_id = item.get("id")
        if line_id is not None and line_id not in own_ids:
            problems.append(f"第 {index} 行 id={line_id} 不属于记录 #{current}")

    for line_id in window.entry_deleted_ids:
        if line_id not in own_ids:
            problems.append(f"待删 id={line_id} 不属于记录 #{current}")

    known = [item for item in window.entry_lines if item.get("id") is not None]
    if current is not None and len(known) > len(own_ids):
        problems.append(f"带 id 的行 {len(known)} 条，库里只有 {len(own_ids)} 条")

    return problems


class EntryStateInvariantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            appmod.configure_font(cls.app)
            cls.app.setStyleSheet(appmod.STYLE)

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "state.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        self.user = self.db.verify_user("李刻勤", "1234")
        self._patches = [
            mock.patch.object(QMessageBox, "information", return_value=QMessageBox.Ok),
            mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok),
            mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes),
        ]
        for patch in self._patches:
            patch.start()
        self.win = MainWindow(self.db, self.user)

    def tearDown(self):
        for patch in self._patches:
            patch.stop()
        for attr in ("_query_refresh_timer", "_stats_refresh_timer"):
            timer = getattr(self.win, attr, None)
            if timer is not None:
                timer.stop()
        self.win.close()
        self._temp.cleanup()

    def assertConsistent(self, stage):
        problems = state_problems(self.win)
        self.assertEqual(problems, [], f"{stage}：状态与库不一致 → " + "；".join(problems))

    def test_new_record_then_save_then_reopen(self):
        self.win.name_edit.setText("甲")
        self.win.entry_lines = [line("chest", 4700, 800), line("lab", 11300, 2600)]
        self.win.refresh_entry_table()
        self.assertConsistent("新建录入后（尚未入库）")

        self.win.manual_save_record()
        record_id = self.db.list_records()[0]["id"]
        self.assertConsistent("保存后（页面已清空）")

        self.win._open_record(record_id)
        self.assertConsistent("重新打开后")

    def test_edit_and_repeat_save(self):
        record_id = self.db.create_record("2026-11-13", "单位刷卡", "单位", "乙",
                                          [line("chest", 4700, 800)], operator="李刻勤")
        self.win._open_record(record_id)
        self.win.entry_lines.append(line("lab", 11300, 2600))
        self.win.refresh_entry_table()
        self.assertConsistent("加一行后（尚未保存）")

        for attempt in range(3):
            self.win.manual_save_record()
            self.assertConsistent(f"第 {attempt + 1} 次保存后")

        self.assertEqual(len(self.db.get_record(record_id)["items"]), 2)

    def test_delete_line_then_save(self):
        record_id = self.db.create_record("2026-11-13", "单位刷卡", "单位", "丙",
                                          [line("chest", 4700, 800),
                                           line("lab", 11300, 2600)], operator="李刻勤")
        self.win._open_record(record_id)
        removed = self.win.entry_lines.pop()
        self.win.entry_deleted_ids.append(removed["id"])
        self.win.refresh_entry_table()
        self.assertConsistent("删一行后（尚未保存）")

        self.win.manual_save_record()
        self.assertConsistent("删除保存后")
        self.assertEqual(len(self.db.get_record(record_id)["items"]), 1)
        self.assertEqual(self.win.entry_deleted_ids, [], "保存后待删列表必须清空")

    def test_package_apply_then_save(self):
        self.db.save_package("健康证", [{"code": "chest", "quantity": 1}],
                             charge_cents=8000)
        package_id = self.db.get_packages()[0]["id"]
        self.win.name_edit.setText("丁")
        self.win._refresh_entry_packages()          # 新套餐要刷进下拉才找得到
        self.win.package_combo.setCurrentIndex(self.win.package_combo.findData(package_id))
        self.win.apply_package()
        self.assertConsistent("套用套餐后")

        self.win.manual_save_record()
        record = self.db.list_records()[0]
        self.assertEqual(record["real_cents"], 8000)
        self.assertConsistent("套用后保存")

    def test_delete_record_then_new(self):
        record_id = self.db.create_record("2026-11-13", "单位刷卡", "单位", "戊",
                                          [line("chest", 4700, 800)], operator="李刻勤")
        self.win._open_record(record_id)
        self.assertConsistent("打开后")

        self.win.refresh_records()
        row = next(i for i in range(self.win.query_table.rowCount())
                   if self.win.query_table.item(i, 0).data(0x0100) == record_id)
        self.win.query_table.selectRow(row)
        self.win.delete_selected_record()
        self.assertConsistent("删除当前记录后")
        self.assertIsNone(self.win.current_record_id)
        self.assertEqual(self.win.entry_lines, [])


if __name__ == "__main__":
    unittest.main()
