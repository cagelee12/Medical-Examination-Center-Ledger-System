# -*- coding: utf-8 -*-
"""删账再登记，不能把旧项目带出来。

前台反馈的现象：给某个人存了多个项目 → 到记录查询删掉这条 → 回登记页重新登记
同一个人 → 查询里这条账带着已经删掉的旧项目。

直接原因在保存路径上：界面把「来源行 id」一起提交，如果这个 id **不属于当前记录**
（典型来源是界面残留了已删除记录的行），旧代码 `existing.get(id)` 取不到就当成新行
插入，于是旧项目被搬进了新账。数据库层以前没有任何校验，属于静默串账。

这里的三个用例分别盯住：删除是否彻底、陌生 id 是否被拒、删后重登是否干净。
"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from ledger.database import Database


def _line(code, price, final):
    return {"code": code, "quantity": 1, "unit_price_cents": price,
            "final_amount_cents": final}


ITEMS = [_line("chest", 4700, 800), _line("lab", 11300, 2600)]


class DeleteAndReRegisterTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._temp.name) / "int.db")

    def tearDown(self):
        self._temp.cleanup()

    def _items_of(self, record_id):
        return self.db.get_record(record_id)["items"]

    def _total_lines(self):
        with self.db.session() as conn:
            return conn.execute("SELECT COUNT(*) FROM record_items").fetchone()[0]

    def test_delete_removes_items_too(self):
        """删记录要把明细一起删掉，不能留孤儿。"""
        rid = self.db.create_record("2026-11-12", "单位刷卡", "单位", "赵六",
                                    list(ITEMS), operator="李刻勤")
        self.assertEqual(self._total_lines(), 2)
        self.db.delete_record(rid)
        self.assertEqual(self._total_lines(), 0, "明细必须跟着记录一起删")
        self.assertEqual(self.db.list_records(), [])

    def test_line_from_other_record_is_rejected(self):
        """带着别处行 id 的明细会被拒绝，不会被静默插入。"""
        other = self.db.create_record("2026-11-11", "单位刷卡", "单位", "钱七",
                                      list(ITEMS), operator="李刻勤")
        foreign_id = self._items_of(other)[0]["id"]

        rid = self.db.create_record("2026-11-12", "单位刷卡", "单位", "赵六",
                                    [_line("chest", 4700, 800)], operator="李刻勤")
        before = len(self._items_of(rid))

        with self.assertRaises(ValueError) as ctx:
            self.db.update_record(
                rid, "2026-11-12", "单位刷卡", "单位", "赵六",
                [_line("chest", 4700, 800),
                 {**_line("lab", 11300, 2600), "id": foreign_id}],
                operator="李刻勤", deleted_ids=[])
        self.assertIn("来源对不上", str(ctx.exception))
        self.assertEqual(len(self._items_of(rid)), before, "被拒绝时不能改动任何明细")
        self.assertEqual(len(self._items_of(other)), 2, "另一条记录也不能被影响")

    def test_line_with_unknown_id_is_rejected(self):
        rid = self.db.create_record("2026-11-12", "单位刷卡", "单位", "赵六",
                                    [_line("chest", 4700, 800)], operator="李刻勤")
        with self.assertRaises(ValueError):
            self.db.update_record(
                rid, "2026-11-12", "单位刷卡", "单位", "赵六",
                [_line("chest", 4700, 800),
                 {**_line("lab", 11300, 2600), "id": 999999}],
                operator="李刻勤", deleted_ids=[])
        self.assertEqual(len(self._items_of(rid)), 1)

    def test_re_register_after_delete_starts_clean(self):
        """完整走一遍：存 3 项 → 删 → 同人重新登记 1 项，只有新那 1 项。"""
        first = self.db.create_record("2026-11-12", "单位刷卡", "单位", "赵六",
                                      [_line("general", 0, 0),
                                       _line("chest", 4700, 800),
                                       _line("lab", 11300, 2600)], operator="李刻勤")
        self.assertEqual(len(self._items_of(first)), 3)
        self.db.delete_record(first)

        second = self.db.create_record("2026-11-12", "单位刷卡", "单位", "赵六",
                                       [_line("chest", 4700, 800)], operator="李刻勤")
        items = self._items_of(second)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["item_name"], "胸片")
        self.assertEqual(second, first + 1, "id 不复用，新记录是全新的一条")
        self.assertEqual(self._total_lines(), 1, "库里只该剩这一行明细")


class AppendCarriesOnlyNewLinesTests(unittest.TestCase):
    """补录（追加到同客户已有台账）只能带"还没入库的新行"。

    前台实际踩到的：删掉一条录错的账 → 重新登记同一人 → 弹"发现同客户"选「补录」→
    登记页冒出了已经删掉的那条的项目，之后双击那条记录也一直带着它们。
    原因是补录把 entry_lines 整份搬过去，里面带 id 的旧行落到目标记录上，
    保存时对该记录来说是"陌生 id"，被静默插成了新明细。
    """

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
        self.db = Database(Path(self._temp.name) / "append.db")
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

    def _line(self, code, price, final):
        return {"code": code, "quantity": 1, "unit_price_cents": price,
                "final_amount_cents": final}

    def test_pending_lines_lose_their_ids(self):
        """带 id 的行搬进目标记录时必须失去 id，变成真正的新行。"""
        target = self.db.create_record(
            "2026-11-12", "单位刷卡", "单位", "赵六",
            [self._line("chest", 4700, 800)], operator="李刻勤")
        source_rows = self.db.get_record(target)["items"]

        # 模拟：页面上残留了别的记录（已删除那条）的行，带着行 id
        stale = {"code": "lab", "quantity": 1, "unit_price_cents": 11300,
                 "final_amount_cents": 2600, "id": source_rows[0]["id"]}
        self.win._open_record(target, pending_lines=[dict(stale)])
        carried = [line for line in self.win.entry_lines if line["code"] == "lab"]
        self.assertTrue(carried, "新行应该被带进来")
        self.assertIsNone(carried[0].get("id"), "带过来的行不能再挂着原记录的 id")

    def test_append_does_not_duplicate_old_items(self):
        """补录后目标记录只多一行新明细，不会冒出别的账的项目。"""
        target = self.db.create_record(
            "2026-11-12", "单位刷卡", "单位", "赵六",
            [self._line("chest", 4700, 800)], operator="李刻勤")
        foreign_id = self.db.get_record(target)["items"][0]["id"]

        self.win._open_record(target, pending_lines=[{
            "code": "lab", "quantity": 1, "unit_price_cents": 11300,
            "final_amount_cents": 2600, "id": foreign_id}])
        self.win.entry_dirty = True
        self.win._save_record_now()

        items = self.db.get_record(target)["items"]
        self.assertEqual(len(items), 2, "原有 1 行 + 新增 1 行")
        self.assertEqual(sorted(i["item_name"] for i in items), ["化验", "胸片"])
        self.assertEqual(len({i["id"] for i in items}), 2, "两行必须是不同的明细")

    def test_reopen_shows_only_saved_items(self):
        """保存后再打开（等同双击查询页那条），看到的必须是刚存的那几行。"""
        target = self.db.create_record(
            "2026-11-12", "单位刷卡", "单位", "赵六",
            [self._line("chest", 4700, 800)], operator="李刻勤")
        foreign_id = self.db.get_record(target)["items"][0]["id"]
        self.win._open_record(target, pending_lines=[{
            "code": "lab", "quantity": 1, "unit_price_cents": 11300,
            "final_amount_cents": 2600, "id": foreign_id}])
        self.win.entry_dirty = True
        self.win._save_record_now()

        self.win._open_record(target)
        codes = [line["code"] for line in self.win.entry_lines]
        self.assertEqual(sorted(codes), ["chest", "lab"])


class RepeatedSaveTests(unittest.TestCase):
    """编辑已有台账后连点「立即保存」，不能每次都多插一行。

    前台实际踩到的：双击一条账 → 加一个项目 → 连点几次保存，
    登记页只显示新增的那一项，查询页和库里却多出好几行（点 3 次涨 3 行）。
    原因是保存后没有把新行的 id 回填到界面，下一轮又把它们当成"新增"重插。
    """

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
        self.db = Database(Path(self._temp.name) / "repeat.db")
        self.db.create_user("李刻勤", "1234", is_admin=True)
        self.user = self.db.verify_user("李刻勤", "1234")
        from unittest import mock

        from PySide6.QtWidgets import QMessageBox
        self._patches = [
            mock.patch.object(QMessageBox, "information", return_value=QMessageBox.Ok),
            mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok),
            mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes),
        ]
        for patch in self._patches:
            patch.start()
        from ledger.main_window import MainWindow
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

    def _line(self, code, price, final):
        return {"code": code, "quantity": 1, "unit_price_cents": price,
                "final_amount_cents": final}

    def test_saving_repeatedly_does_not_duplicate_lines(self):
        rid = self.db.create_record("2026-11-12", "单位刷卡", "单位", "甲",
                                    [self._line("chest", 4700, 800)], operator="李刻勤")
        self.win._open_record(rid)
        self.win.entry_lines.append(self._line("lab", 11300, 2600))
        self.win.refresh_entry_table()

        for _ in range(3):
            self.win.manual_save_record()

        items = self.db.get_record(rid)["items"]
        self.assertEqual(len(items), 2, "连点三次保存也只该有 2 行")
        self.assertEqual(sorted(i["item_name"] for i in items), ["化验", "胸片"])
        self.assertEqual(self.win.entry_lines[1].get("id"), items[-1]["id"],
                         "保存后要把新行的 id 回填到界面")

    def test_reopen_after_repeated_save_shows_each_line_once(self):
        rid = self.db.create_record("2026-11-12", "单位刷卡", "单位", "甲",
                                    [self._line("chest", 4700, 800)], operator="李刻勤")
        self.win._open_record(rid)
        self.win.entry_lines.append(self._line("lab", 11300, 2600))
        self.win.refresh_entry_table()
        for _ in range(2):
            self.win.manual_save_record()

        self.win._open_record(rid)
        codes = [line["code"] for line in self.win.entry_lines]
        self.assertEqual(sorted(codes), ["chest", "lab"], "重新打开不该看到重复行")

    def test_amount_follows_new_line_when_no_package_price(self):
        """没有套餐打包价时，加项目后总额要跟着涨。"""
        rid = self.db.create_record("2026-11-12", "单位刷卡", "单位", "甲",
                                    [self._line("chest", 4700, 800)], operator="李刻勤")
        before = self.db.get_record(rid)["total_cents"]
        self.win._open_record(rid)
        self.win.entry_lines.append(self._line("lab", 11300, 2600))
        self.win.refresh_entry_table()
        self.win.manual_save_record()
        self.assertEqual(self.db.get_record(rid)["total_cents"], before + 2600)


if __name__ == "__main__":
    unittest.main()
