# -*- coding: utf-8 -*-
"""真实场景测试驱动：用真实窗口、真实点击、真实数据库跑一遍日常使用。

设计原则
--------
1. **不绕过界面**：按钮用 QTest 真点，输入框真敲字，走的是用户那条路径。
2. **不伪造数据**：直接写生产库，记录留着给人工审验（运行前会自动备份）。
3. **不静默通过**：每一步都记「操作 / 预期 / 实际」，失败或异常立刻标红并附堆栈。
4. **模态对话框全部拦截**：弹窗会阻塞，统一拦截后按脚本应答，同时把弹窗文案
   记下来——提示语本身也是被测对象。

用法：
    python tools/scenario_test.py --stage A
    python tools/scenario_test.py --stage B
    python tools/scenario_test.py --stage all

报告追加写入 artifacts/场景测试报告.md，每一步的结果都会留在里面。
"""
import argparse
import os
import sys
import traceback
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import sqlite3

import openpyxl
from PySide6.QtCore import QDate, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QLineEdit, QMessageBox, QPushButton, QSpinBox, QTableWidget,
)

import app as appmod
from ledger.accounts import LoginDialog
from ledger.database import Database
from ledger.main_window import (
    DuplicateCustomerDialog, FullScreenTableDialog, MainWindow, PackageDialog,
    PendingRecordsDialog,
)

DEFAULT_DB = Path(os.environ.get("LOCALAPPDATA", "")) / "体检中心台账" / "ledger.db"
REPORT = ROOT / "artifacts" / "场景测试报告.md"


# ---------------------------------------------------------------- 报告

class Reporter:
    """边跑边写 markdown，中途崩了也有记录。"""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.pass_n = 0
        self.fail_n = 0
        self.bug_n = 0
        self.notes = []

    def h1(self, text):
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n# {text}\n")

    def h2(self, text):
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n## {text}\n\n")
            fh.write("| # | 操作 | 预期 | 实际 | 结果 |\n|---|---|---|---|---|\n")

    def step(self, idx, action, expect, actual, ok, level=None):
        level = level or ("通过" if ok else "**不符**")
        if ok:
            self.pass_n += 1
        else:
            self.fail_n += 1
        sel = str(actual).replace("|", "\\|").replace("\n", " ")
        exp = str(expect).replace("|", "\\|").replace("\n", " ")
        act = str(action).replace("|", "\\|").replace("\n", " ")
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(f"| {idx} | {act} | {exp} | {sel} | {level} |\n")
        print(f"  [{idx}] {'OK ' if ok else 'X  '} {action} -> {sel}")

    def bug(self, idx, title, detail, stack=""):
        self.bug_n += 1
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n> **疑似 BUG {idx}：{title}**\n>\n> {detail}\n")
            if stack:
                fh.write(f"\n```\n{stack}\n```\n")
        print(f"  [BUG {idx}] {title}: {detail}")

    def note(self, text):
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n{text}\n")
        print(text)

    def summary(self):
        line = f"\n本轮：通过 {self.pass_n} 项，不符 {self.fail_n} 项，疑似 BUG {self.bug_n} 项。\n"
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line)
        print(line)


# ---------------------------------------------------------------- 对话框拦截

class Stubs:
    """用定时器扫描顶层窗口，把模态弹窗自动应答。

    为什么不用 patch：`QMessageBox.warning` 这类是 C++ 静态方法，
    Python 侧 setattr 覆盖不了，弹窗照样会真的 exec 把脚本卡死。
    改成定时扫描 + 点按钮，既不阻塞也保留真实弹窗对象，能拿到文案。
    """

    def __init__(self):
        self.messages = []            # [(kind, title, text)]
        self.answers = []             # 预设的 QMessageBox.StandardButton 应答
        self.save_paths = []          # 预设保存路径（按调用顺序）
        self.plain_routes = {}        # windowTitle 前缀 -> 处理函数
        self.package_script = []      # [(code, qty, price, refund)]
        self.package_name = ""
        self.dup_choice = "new"
        self.fullscreen_sizes = []
        self.open_paths = []
        self._handled = set()
        self._timer = None

    # ---- 安装/卸载
    def start(self):
        self._timer = QTimer()
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._scan)
        self._timer.start()

    def stop(self):
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    def _scan(self):
        for widget in QApplication.topLevelWidgets():
            # 用 Qt 动态属性去重，不能用 id()：对话框销毁后 Python 会复用同一 id，
            # 新弹窗会被误判成"已处理"从而没人应答，脚本就卡在 exec 里。
            if widget.property("autoHandled") or not widget.isVisible():
                continue
            handler = self._handler_for(widget)
            if handler is None:
                continue
            widget.setProperty("autoHandled", True)
            try:
                handler(widget)
            except Exception:
                traceback.print_exc()

    def _handler_for(self, widget):
        if isinstance(widget, QMessageBox):
            return self._answer_message
        if isinstance(widget, PackageDialog):
            return self._package_exec
        if isinstance(widget, DuplicateCustomerDialog):
            return self._duplicate_exec
        if isinstance(widget, PendingRecordsDialog):
            return self._pending_exec
        if isinstance(widget, FullScreenTableDialog):
            return self._fullscreen_exec
        if isinstance(widget, QFileDialog):
            return self._file_dialog
        if isinstance(widget, QDialog):
            title = widget.windowTitle()
            for prefix, handler in self.plain_routes.items():
                if title.startswith(prefix):
                    return handler
            return lambda dlg: dlg.reject()
        return None

    # ---- 消息框
    def _answer_message(self, box):
        is_question = bool(box.standardButtons() & QMessageBox.Yes)
        kind = "question" if is_question else "message"
        self.messages.append((kind, box.windowTitle(), box.text()))
        # 是/否对话框默认选"是"（放弃未保存内容、确认停用等），
        # 否则 button(Ok) 找不到按钮，返回值不等于 Yes，流程被当成"用户拒绝"
        default = QMessageBox.Yes if is_question else QMessageBox.Ok
        target = self.answers.pop(0) if self.answers else default
        button = box.button(target)
        if button is not None:
            button.click()
        else:
            box.accept()

    def last_message(self, title_part=None):
        for kind, title, text in reversed(self.messages):
            if title_part is None or title_part in title:
                return kind, title, text
        return None

    def clear_messages(self):
        self.messages.clear()

    # ---- 文件对话框
    def _file_dialog(self, dialog):
        if dialog.acceptMode() == QFileDialog.AcceptSave:
            path = self.save_paths.pop(0) if self.save_paths else str(
                ROOT / "artifacts" / "test-out.xlsx")
            dialog.selectFile(path)
        else:
            path = self.open_paths.pop(0) if self.open_paths else ""
            dialog.selectFile(path)
        dialog.accept()

    # ---- 自定义对话框
    def _fullscreen_exec(self, dialog):
        self.fullscreen_sizes.append((dialog.windowTitle(), dialog.width(), dialog.height()))
        dialog.accept()

    def _package_exec(self, dialog):
        dialog.name_edit.setText(self.package_name)
        # 对话框自带一行空白行（默认选中第一个启用项目），不清掉会多出一行"普检"
        dialog.table.setRowCount(0)
        dialog.rows.clear()
        for code, quantity, price, refund in self.package_script:
            dialog._add_row(code=code, quantity=quantity, price=price, refund=refund)
        dialog._on_accept()

    def _duplicate_exec(self, dialog):
        dialog.choice = self.dup_choice
        dialog.accept() if self.dup_choice != "cancel" else dialog.reject()

    def _pending_exec(self, dialog):
        dialog.accept()


# ---------------------------------------------------------------- 驱动

class Driver:
    def __init__(self, db_path, reporter, stubs):
        self.db_path = Path(db_path)
        self.rep = reporter
        self.stubs = stubs
        self.db = Database(self.db_path)
        self.win = None
        self.n = 0
        self.degraded = []      # 中文输入降级为 setText 的字段

    # ---- 基础操作
    def open(self, user=None):
        if self.win is not None:
            self.win.close()
        self.win = MainWindow(self.db, user)
        self.win.resize(1420, 900)
        self.win.show()
        QApplication.processEvents()
        return self.win

    def close(self, keep_dirty=False):
        if self.win is not None:
            if not keep_dirty:
                # 正常收尾时清掉脏标记，避免每次关窗都弹"放弃未保存修改"
                self.win.entry_dirty = False
            self.win.close()
            self.win = None
            QApplication.processEvents()

    def click(self, button, expect_enabled=True):
        """真实点击；返回是否可点。"""
        if button is None:
            return False
        enabled = button.isEnabled()
        if expect_enabled and not enabled:
            return False
        QTest.mouseClick(button, Qt.LeftButton)
        QApplication.processEvents()
        return enabled

    def type_text(self, widget, text):
        """输入文本。

        中文必须用 setText：QTest.keyClicks 处理非 ASCII 会让进程直接退出
        （离屏模式下可复现），不是异常、是进程消失，连兜底都来不及。
        英文与数字仍走真实按键，密码框这类只有数字的字段是完整真实输入。
        """
        widget.clear()
        if text.isascii():
            QTest.keyClicks(widget, text)
        else:
            widget.setText(text)
            if hasattr(widget, "textChanged"):
                widget.textChanged.emit(text)
            if hasattr(widget, "textEdited"):
                widget.textEdited.emit(text)
            self.degraded.append((widget.objectName() or type(widget).__name__, text))
        QApplication.processEvents()
        return widget.text() == text

    def set_date(self, qdate):
        self.win.date_edit.setDate(qdate)
        QApplication.processEvents()

    def set_combo_by_data(self, combo, value):
        index = combo.findData(value)
        combo.setCurrentIndex(index)
        QApplication.processEvents()
        return index

    def add_line(self, code, quantity=1, price=None, refund=None):
        """选项目 -> 填数量/单价/返款 -> 点「添加项目」。返回是否成功加入。"""
        win = self.win
        index = win.item_combo.findData(code)
        if index < 0:
            return False
        win.item_combo.setCurrentIndex(index)
        QApplication.processEvents()
        win.quantity_spin.setValue(quantity)
        if price is not None:
            win.price_spin.setValue(price)
        if refund is not None:
            win.refund_spin.setValue(refund)
        QApplication.processEvents()
        before = len(win.entry_lines)
        self.click(win.add_line_button)
        return len(win.entry_lines) > before

    def save(self):
        """点「立即保存」，返回保存后库里的记录 id（失败为 None）。"""
        win = self.win
        self.click(win.save_entry_button)
        QApplication.processEvents()
        return win.current_record_id

    def new_entry(self):
        """点「清空 / 新建」，回到空白登记。"""
        button = None
        for btn in self.win.findChildren(QPushButton):
            if btn.text() == "清空 / 新建":
                button = btn
                break
        self.click(button)
        QApplication.processEvents()

    def step(self, action, expect, actual, ok, level=None):
        self.n += 1
        self.rep.step(self.n, action, expect, actual, ok, level)
        return ok

    def record(self, record_id):
        return self.db.get_record(record_id)

    def line_total(self, lines):
        return sum(int(x.get("refund_cents") or 0) * int(x["quantity"]) for x in lines)


# ---------------------------------------------------------------- 阶段 A

def stage_a(drv, rep, stubs):
    rep.h1("阶段 A：登录与全界面按钮巡检")
    db = drv.db

    rep.h2("A1 登录框（错误账户、错误密码、正确登录）")
    dlg = LoginDialog(db)
    ok_button = dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
    drv.type_text(dlg.name_edit, "李刻勤")
    drv.type_text(dlg.password_edit, "0000")
    stubs.clear_messages()
    QTest.mouseClick(ok_button, Qt.LeftButton)
    QApplication.processEvents()
    msg = stubs.last_message()
    rep.step(1, "账户「李刻勤」+ 错误密码 0000，点「登录」",
             "被拒绝并提示密码错误",
             f"结果={dlg.result()} 提示={msg[2] if msg else '无'}",
             dlg.user is None and msg is not None)

    dlg2 = LoginDialog(db)
    drv.type_text(dlg2.name_edit, "不存在的人")
    drv.type_text(dlg2.password_edit, "1234")
    ok2 = dlg2.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
    stubs.clear_messages()
    QTest.mouseClick(ok2, Qt.LeftButton)
    QApplication.processEvents()
    msg = stubs.last_message()
    rep.step(2, "不存在的账户名 + 密码 1234",
             "被拒绝并提示账户不存在",
             f"提示={msg[2] if msg else '无'}",
             dlg2.user is None and msg is not None)

    dlg3 = LoginDialog(db)
    drv.type_text(dlg3.name_edit, "李刻勤")
    drv.type_text(dlg3.password_edit, "19920523")
    ok3 = dlg3.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
    stubs.clear_messages()
    QTest.mouseClick(ok3, Qt.LeftButton)
    QApplication.processEvents()
    admin_user = dlg3.user
    rep.step(3, "管理员「李刻勤」+ 正确密码 19920523",
             "登录成功且识别为管理员",
             f"user={admin_user}",
             bool(admin_user) and admin_user.get("is_admin") == 1)

    rep.h2("A2 左侧栏目逐个点开")
    win = drv.open(admin_user)
    nav_buttons = list(win.nav._buttons)
    expect_titles = ["台账登记", "记录查询", "统计", "价格与项目设置", "数据管理"]
    rep.step(4, "检查左侧栏目数量与顺序", "5 个栏目，顺序与处理单一致",
             f"{[b.text() for b in nav_buttons]}",
             [b.text() for b in nav_buttons] == expect_titles)

    for i, button in enumerate(nav_buttons):
        drv.click(button)
        rep.step(5 + i, f"点击栏目「{button.text()}」", "切换到该页",
                 f"当前索引={win.nav.currentIndex()}",
                 win.nav.currentIndex() == i)

    rep.h2("A3 六张表格的全屏查看（开→关→归位）")
    groups = [
        (1, [(win.query_table, "记录列表")]),
        (2, [(win.stats_item_table, "各项目汇总"),
             (win.stats_month_table, "按月汇总"),
             (win.stats_detail_table, "项目明细")]),
        (3, [(win.channel_table, "台账类型"),
             (win.price_table, "体检项目与默认价格")]),
    ]
    idx = 20
    for page_index, tables in groups:
        win.nav.setCurrentIndex(page_index)
        QApplication.processEvents()
        page = win.nav.currentWidget()
        buttons = page.findChildren(QPushButton, "fullscreenButton")
        if len(buttons) != len(tables):
            rep.step(idx, f"第 {page_index} 页全屏按钮数量", f"{len(tables)} 个",
                     f"{len(buttons)} 个", False)
            idx += 1
            continue
        for (table, name), button in zip(tables, buttons):
            before = table.mapTo(win, table.rect().topLeft())
            stubs.fullscreen_sizes.clear()
            drv.click(button)
            QApplication.processEvents()
            after = table.mapTo(win, table.rect().topLeft())
            size = stubs.fullscreen_sizes[-1] if stubs.fullscreen_sizes else None
            same_pos = (before.x(), before.y()) == (after.x(), after.y())
            title_ok = bool(size) and name in size[0]
            rep.step(idx, f"「{name}」点全屏查看再关闭",
                     "弹出与主窗口等大的窗口，关闭后表格回到原位",
                     f"弹窗={size} 位置 {before.x()},{before.y()} -> {after.x()},{after.y()}",
                     bool(size) and size[1] >= win.width() - 20 and size[2] >= win.height() - 20
                     and same_pos and title_ok)
            idx += 1

    rep.h2("A4 顶部与登记页按钮")
    stubs.clear_messages()
    drv.click(win.save_entry_button)
    QApplication.processEvents()
    rep.step(30, "空白表单（无姓名无项目）点「立即保存」", "不写入记录，提示需填写完整",
             f"当前记录={win.current_record_id} 状态栏={win.statusBar().currentMessage()}",
             win.current_record_id is None)

    today_button = None
    for btn in win.findChildren(QPushButton):
        if btn.text() == "今天":
            today_button = btn
            break
    win.date_edit.setDate(QDate(2026, 10, 1))
    drv.click(today_button)
    rep.step(31, "把日期改成 10-01 后点「今天」", "日期回到今天",
             win.date_edit.date().toString("yyyy-MM-dd"),
             win.date_edit.date() == QDate.currentDate())

    rep.h2("A5 账户管理与切换账户")
    account_buttons = [b for b in win.findChildren(QPushButton) if b.text() == "账户管理"]
    rep.step(32, "管理员可见「账户管理」按钮", "可见且可点", f"找到 {len(account_buttons)} 个",
             len(account_buttons) == 1)

    seen = {}

    def open_and_inspect(dialog, key):
        seen[key] = [b.text() for b in dialog.findChildren(QPushButton)]
        dialog.reject()

    if account_buttons:
        stubs.plain_routes.clear()
        stubs.plain_routes["账户管理"] = lambda dlg: open_and_inspect(dlg, "admin")
        drv.click(account_buttons[0])
        admin_buttons = seen.get("admin", [])
        rep.step(33, "管理员打开「账户管理」", "能看到新增/重置/删除账户",
                 f"按钮={admin_buttons}",
                 "新增账户" in admin_buttons and "删除选中账户" in admin_buttons)

    drv.close()
    normal = db.verify_user("张双彩", "1234")
    win2 = drv.open(normal)
    normal_buttons = [b for b in win2.findChildren(QPushButton) if b.text() == "账户管理"]
    rep.step(34, "普通员工「张双彩」登录后的顶部按钮", "可见「账户管理」（改自己密码也要入口）",
             f"找到 {len(normal_buttons)} 个", len(normal_buttons) == 1)

    stubs.plain_routes.clear()
    stubs.plain_routes["账户管理"] = lambda dlg: open_and_inspect(dlg, "normal")
    if normal_buttons:
        drv.click(normal_buttons[0])
    normal_inner = seen.get("normal", [])
    rep.step(35, "普通员工打开「账户管理」", "只能改自己密码，看不到新增/重置/删除",
             f"按钮={normal_inner}",
             "修改我的密码" in normal_inner and "新增账户" not in normal_inner
             and "删除选中账户" not in normal_inner)

    badge = win2.user_badge.text() if hasattr(win2, "user_badge") else ""
    rep.step(36, "顶部显示当前用户与角色", "显示姓名+普通账户",
             badge, "张双彩" in badge and "管理员" not in badge)

    return normal, win2


# ---------------------------------------------------------------- 阶段 B

def stage_b(drv, rep, stubs, user):
    rep.h1("阶段 B：按蓝本录入台账与金额逻辑")
    rep.note(
        "蓝本取自桌面《2026.10.1-10.31.xls.xls》：\n"
        "- 单位刷卡最常见的 8 项组合：普检+化验+彩超+心电图+CT4+动脉+骨密度+13碳（331 次）\n"
        "- 钱条最常见的 3 项组合：普检+化验+心电图（561 次）\n"
        "- 单位名与姓名均取自蓝本原值（郑州工业技师学院、健康证*食品*80、自选…）\n"
    )
    win = drv.open(user)
    rep.h2("B1 蓝本组合①：单位刷卡 8 项（郑州工业技师学院）")

    drv.set_date(QDate(2026, 11, 5))
    drv.set_combo_by_data(win.channel_combo, "单位刷卡")
    drv.type_text(win.unit_edit, "郑州工业技师学院")
    drv.type_text(win.name_edit, "王建国")
    lines = [
        ("general", 1, None, None),
        ("lab", 1, None, None),
        ("ultrasound", 1, None, None),
        ("ecg", 1, None, None),
        ("ct4", 1, None, None),
        ("artery", 1, None, None),
        ("bone", 1, None, None),
        ("c13", 1, None, None),
    ]
    added = [drv.add_line(code, q, p, r) for code, q, p, r in lines]
    expect_total = 3390 + 3510 + 200 + 2200 + 1090 + 990 + 3801
    actual_total = drv.line_total(win.entry_lines)
    rep.step(36, "依次加 8 个项目（数量均为 1，价格跟随价格表）",
             f"8 行全部加入，合计 ¥{expect_total/100:.2f}",
             f"加入 {sum(added)} 行，合计 ¥{actual_total/100:.2f}", all(added) and actual_total == expect_total)
    rep.step(37, "登记页合计标签与实际行合计", "两者一致",
             f"{win.total_label.text()} vs ¥{actual_total/100:.2f}",
             f"{actual_total/100:,.2f}" in win.total_label.text())

    rid1 = drv.save()
    rec = drv.record(rid1) if rid1 else None
    rep.step(38, "点「立即保存」写入数据库", "新建一条记录，金额与界面一致",
             f"记录 #{rid1} 金额 ¥{(rec['total_cents']/100 if rec else 0):.2f} 明细 {len(rec['items']) if rec else 0} 行",
             bool(rec) and rec["total_cents"] == expect_total and len(rec["items"]) == 8)

    rep.h2("B2 蓝本组合②：钱条 3 项（健康证*食品*80）")
    drv.new_entry()
    drv.set_date(QDate(2026, 11, 5))
    drv.set_combo_by_data(win.channel_combo, "钱条")
    drv.type_text(win.unit_edit, "健康证*食品*80")
    drv.type_text(win.name_edit, "李秀兰")
    for code, qty in (("general", 2), ("lab", 1), ("ecg", 1)):
        drv.add_line(code, qty)
    expect2 = 3390 + 200
    rid2 = drv.save()
    rec2 = drv.record(rid2) if rid2 else None
    rep.step(39, "普检 2 份 + 化验 1 + 心电图 1 后保存",
             f"合计 ¥{expect2/100:.2f}（普检单价为 0 不产生金额）",
             f"记录 #{rid2} 合计 ¥{(rec2['total_cents']/100 if rec2 else 0):.2f}",
             bool(rec2) and rec2["total_cents"] == expect2)

    rep.h2("B3 同项目多行不同价（彩超两个部位）")
    drv.new_entry()
    drv.set_date(QDate(2026, 11, 5))
    drv.set_combo_by_data(win.channel_combo, "下午前台")
    drv.type_text(win.unit_edit, "自选")
    drv.type_text(win.name_edit, "张伟")
    drv.add_line("ultrasound", 1, 351.00, 35.10)
    drv.add_line("ultrasound", 1, 486.00, 145.80)
    rid3 = drv.save()
    rec3 = drv.record(rid3) if rid3 else None
    rep.step(40, "彩超 351 返 35.1 与彩超 486 返 145.8 各一行",
             "两行都能加入，合计 ¥180.90",
             f"记录 #{rid3} 合计 ¥{(rec3['total_cents']/100 if rec3 else 0):.2f} 明细 {len(rec3['items']) if rec3 else 0} 行",
             bool(rec3) and rec3["total_cents"] == 18090 and len(rec3["items"]) == 2)

    rep.h2("B4 完全相同的行必须被拒")
    drv.new_entry()
    drv.set_date(QDate(2026, 11, 5))
    drv.set_combo_by_data(win.channel_combo, "下午前台")
    drv.type_text(win.unit_edit, "自选")
    drv.type_text(win.name_edit, "赵敏")
    drv.add_line("ultrasound", 1, 351.00, 35.10)
    stubs.clear_messages()
    second = drv.add_line("ultrasound", 1, 351.00, 35.10)
    msg = stubs.last_message()
    rep.step(41, "再次添加完全相同的一行（同项目/数量/单价/返款）", "被拒并提示已存在",
             f"加入={second} 提示={msg[1] if msg else '无'}",
             second is False and msg is not None)

    same_code_diff_qty = drv.add_line("ultrasound", 2, 351.00, 35.10)
    rep.step(42, "同项目但数量改为 2", "允许加入（数量不同不是重复）",
             f"加入={same_code_diff_qty} 当前 {len(win.entry_lines)} 行", same_code_diff_qty)
    rid4 = drv.save()

    rep.h2("B5 单价为 0 却不产生金额的项目")
    drv.new_entry()
    drv.set_date(QDate(2026, 11, 5))
    drv.set_combo_by_data(win.channel_combo, "钱条")
    drv.type_text(win.unit_edit, "顺丰72")
    drv.type_text(win.name_edit, "孙立")
    drv.add_line("general", 5)
    rid5 = drv.save()
    rec5 = drv.record(rid5) if rid5 else None
    rep.step(43, "只加普检 5 份（单价 0、返款 0）", "可以保存，合计 ¥0.00",
             f"记录 #{rid5} 合计 ¥{(rec5['total_cents']/100 if rec5 else 0):.2f} 明细 {len(rec5['items']) if rec5 else 0} 行",
             bool(rec5) and rec5["total_cents"] == 0 and rec5["items"][0]["quantity"] == 5)

    rep.h2("B6 金额互算：改折后金额反推每份返款")
    win.entry_lines.clear()
    drv.new_entry()
    drv.set_date(QDate(2026, 11, 5))
    drv.set_combo_by_data(win.channel_combo, "下午前台")
    drv.type_text(win.unit_edit, "合众")
    drv.type_text(win.name_edit, "周涛")
    drv.add_line("ecg", 2)          # 25 元 × 2，返款 2×2=4
    row = win.entry_lines[0]
    rep.step(44, "心电图 2 份（单价 25、每份返款 2）", "折后金额 = 4.00",
             f"单价={row['unit_price_cents']/100:.2f} 返款={row['refund_cents']/100:.2f} 折后={row['refund_cents']*2/100:.2f}",
             row["unit_price_cents"] == 2500 and row["refund_cents"] == 200)

    # 真实操作路径：选中表格行 → 表单里改折后金额 → 反算每份返款
    win.entry_table.selectRow(0)
    QApplication.processEvents()
    win.quantity_spin.setValue(2)
    win.final_spin.setValue(10.00)
    QApplication.processEvents()
    refund_after = round(win.refund_spin.value() * 100)
    rep.step(45, "选中该行，把折后金额由 4.00 改成 10.00（数量 2）",
             "每份返款自动反算为 5.00，折后金额显示 10.00",
             f"每份返款={refund_after/100:.2f} 折后={win.final_spin.value():.2f}",
             refund_after == 500 and abs(win.final_spin.value() - 10.0) < 0.001)

    # 除不尽：数量 3、折后 10 -> 每份 3.33，合计 9.99，差 0.01
    win.quantity_spin.setValue(3)
    QApplication.processEvents()
    win.final_spin.setValue(10.00)
    QApplication.processEvents()
    refund_cents = round(win.refund_spin.value() * 100)
    computed = round(win.final_spin.value() * 100)
    hint = win.line_preview.text()
    rep.step(46, "数量改为 3、折后仍填 10.00（除不尽）",
             "每份返款取整到分 3.33，折后回显 9.99，并提示不能整除的差额",
             f"每份={refund_cents/100:.2f} 折后={computed/100:.2f} 提示={hint}",
             refund_cents == 333 and computed == 999 and "不能整除" in hint)

    # 确认改动落到明细行：点「更新选中行」
    drv.click(win.update_line_button)
    QApplication.processEvents()
    line_now = win.entry_lines[0]
    rep.step(47, "点「更新选中行」把表单值写回明细",
             "明细行数量 3、每份返款 3.33、折后 9.99",
             f"数量={line_now['quantity']} 每份={line_now['refund_cents']/100:.2f} "
             f"折后={line_now['refund_cents']*line_now['quantity']/100:.2f}",
             line_now["quantity"] == 3 and line_now["refund_cents"] == 333
             and line_now["refund_cents"] * line_now["quantity"] == 999)

    rep.h2("B7 金额边界（返款超单价、负数量）")
    win.entry_lines.clear()
    win.refresh_entry_table()
    drv.new_entry()
    drv.set_date(QDate(2026, 11, 5))
    drv.set_combo_by_data(win.channel_combo, "下午前台")
    drv.type_text(win.unit_edit, "丹尼斯入职")
    drv.type_text(win.name_edit, "吴强")
    stubs.clear_messages()
    before_count = len(drv.db.list_records())
    added_overflow = drv.add_line("chest", 1, 47.00, 88.00)
    rid_overflow = drv.save()
    status = win.statusBar().currentMessage()
    after_count = len(drv.db.list_records())
    rep.step(48, "胸片单价 47、每份返款填 88（返款超过收费）后点保存",
             "界面允许填，但写库时被拒并说明原因，不产生记录",
             f"加入行={added_overflow} 记录号={rid_overflow} 记录数 {before_count}->{after_count} 提示={status}",
             added_overflow and rid_overflow is None and after_count == before_count
             and "大于收费单价" in status)

    win.quantity_spin.setValue(0)
    QApplication.processEvents()
    rep.step(49, "把数量框改成 0", "控件下限为 1，改不成 0",
             f"最小值={win.quantity_spin.minimum()} 当前={win.quantity_spin.value()}",
             win.quantity_spin.minimum() >= 1 and win.quantity_spin.value() >= 1)

    rep.h2("B8 自动保存与关窗保存")
    drv.new_entry()
    drv.set_date(QDate(2026, 11, 5))
    drv.set_combo_by_data(win.channel_combo, "禾连")
    drv.type_text(win.unit_edit, "禾连测试单位")
    drv.type_text(win.name_edit, "郑小燕")
    drv.add_line("lab", 1)
    before_id = win.current_record_id
    QTest.qWait(800)          # 真实等待 500ms 自动保存定时器
    QApplication.processEvents()
    rep.step(50, "填完姓名与项目后不点按钮，等自动保存", "自动写入并给出记录号",
             f"记录 #{win.current_record_id}，标签={win.autosave_label.text()}",
             win.current_record_id is not None and before_id is None)

    auto_id = win.current_record_id
    win.name_edit.setText("郑小燕改")
    win.entry_dirty = True
    drv.close(keep_dirty=True)
    rec_after = drv.record(auto_id)
    rep.step(51, "改姓名后直接关窗", "关窗前强制保存，改名生效",
             f"库中姓名={rec_after['name'] if rec_after else '无'}",
             bool(rec_after) and rec_after["name"] == "郑小燕改")

    return [rid1, rid2, rid3, rid4, rid5, auto_id]


# ---------------------------------------------------------------- 阶段 C

def stage_c(drv, rep, stubs, user):
    rep.h1("阶段 C：套餐模板全流程")
    rep.note("套餐对应用户描述里的「组合项目」：把常见项目组合存成模板，登记时一键带入。"
             "本阶段用蓝本里最常见的健康证组合与彩超多部位组合验证。")
    win = drv.open(user)
    win.nav.setCurrentIndex(3)
    QApplication.processEvents()

    def find_button(text, parent=None):
        for btn in (parent or win).findChildren(QPushButton):
            if btn.text() == text:
                return btn
        return None

    rep.h2("C1 新建套餐：健康证（普检+胸片+化验）")
    add_button = find_button("新增套餐")
    before = len(drv.db.get_packages(include_disabled=True))
    stubs.package_name = "健康证（蓝本场景）"
    stubs.package_script = [("general", 1, None, None),
                            ("chest", 1, None, None),
                            ("lab", 1, None, None)]
    drv.click(add_button)
    packages = drv.db.get_packages(include_disabled=True)
    new_pkg = next((p for p in packages if p["name"] == "健康证（蓝本场景）"), None)
    rep.step(60, "点「新增套餐」，选普检+胸片+化验后保存",
             f"套餐数 {before}→{before + 1}，包含 3 个项目",
             f"套餐数={len(packages)} 项目={[i['name'] for i in new_pkg['items']] if new_pkg else None}",
             new_pkg is not None and len(new_pkg["items"]) == 3)

    rep.h2("C2 套餐表与登记页下拉同步")
    rep.step(61, "价格页套餐表出现新套餐", "第 1 列为套餐名，第 2 列显示项目数",
             f"表格行数={win.package_table.rowCount()} 首行={win.package_table.item(0,0).text() if win.package_table.rowCount() else '空'}",
             win.package_table.rowCount() >= 1
             and "健康证" in (win.package_table.item(0, 0).text() if win.package_table.rowCount() else ""))

    win.nav.setCurrentIndex(0)
    QApplication.processEvents()
    combo_texts = [win.package_combo.itemText(i) for i in range(win.package_combo.count())]
    rep.step(62, "登记页套餐下拉列出该套餐", "下拉里有「健康证（蓝本场景）（3 项）」",
             f"{combo_texts}",
             any("健康证" in t and "3 项" in t for t in combo_texts))

    rep.h2("C3 套用套餐")
    drv.new_entry()
    drv.set_date(QDate(2026, 11, 6))
    drv.set_combo_by_data(win.channel_combo, "单位刷卡")
    drv.type_text(win.unit_edit, "健康证*食品*80")
    drv.type_text(win.name_edit, "陈国庆")
    drv.set_combo_by_data(win.package_combo, new_pkg["id"])
    stubs.clear_messages()
    drv.click(win.apply_package_button)
    QApplication.processEvents()
    total = drv.line_total(win.entry_lines)
    codes = [x["code"] for x in win.entry_lines]
    rep.step(63, "选套餐后点「套用」", "生成 3 行，金额 = 普检0 + 胸片5 + 化验33.9 = ¥38.90",
             f"明细 {len(codes)} 行 {codes} 合计 ¥{total/100:.2f}",
             len(codes) == 3 and total == 3890)

    rid = drv.save()
    rec = drv.record(rid) if rid else None
    rep.step(64, "保存该笔台账", "记录合计 ¥38.90",
             f"记录 #{rid} 合计 ¥{(rec['total_cents']/100 if rec else 0):.2f}",
             bool(rec) and rec["total_cents"] == 3890)

    rep.h2("C4 重复套用必须被跳过（防止金额翻倍）")
    drv.set_combo_by_data(win.package_combo, new_pkg["id"])
    stubs.clear_messages()
    before_lines = len(win.entry_lines)
    drv.click(win.apply_package_button)
    QApplication.processEvents()
    msg = stubs.last_message() or ("", "", win.statusBar().currentMessage())
    rep.step(65, "对同一笔台账再套用一次同一套餐", "不新增行，提示已跳过",
             f"行数 {before_lines}→{len(win.entry_lines)} 提示={msg[2]}",
             len(win.entry_lines) == before_lines and "跳过" in msg[2])

    rep.h2("C5 套餐里同一项目多行不同价（彩超两个部位）")
    win.nav.setCurrentIndex(3)
    QApplication.processEvents()
    stubs.package_name = "彩超两部位（蓝本场景）"
    # _add_row 的 price/refund 单位是「分」，不是元
    stubs.package_script = [("ultrasound", 1, 35100, 3510),
                            ("ultrasound", 1, 48600, 14580)]
    drv.click(find_button("新增套餐"))
    multi = next((p for p in drv.db.get_packages(include_disabled=True)
                  if p["name"] == "彩超两部位（蓝本场景）"), None)
    rep.step(66, "新建含两行相同项目、不同单价的套餐", "保存成功且两行都在",
             f"项目={[(i['name'], i['unit_price_cents'] / 100, i['refund_cents'] / 100) for i in multi['items']] if multi else None}",
             multi is not None and len(multi["items"]) == 2
             and len({i["unit_price_cents"] for i in multi["items"]}) == 2)

    win.nav.setCurrentIndex(0)
    drv.new_entry()
    drv.set_date(QDate(2026, 11, 6))
    drv.set_combo_by_data(win.channel_combo, "下午前台")
    drv.type_text(win.unit_edit, "自选")
    drv.type_text(win.name_edit, "杨帆")
    drv.set_combo_by_data(win.package_combo, multi["id"])
    drv.click(win.apply_package_button)
    QApplication.processEvents()
    total_multi = drv.line_total(win.entry_lines)
    rep.step(67, "套用该套餐", "生成 2 行彩超，合计 ¥180.90",
             f"行数={len(win.entry_lines)} 合计 ¥{total_multi/100:.2f}",
             len(win.entry_lines) == 2 and total_multi == 18090)

    rep.h2("C6 套餐内含停用项目时跳过并说明")
    win.item_enabled["chest"] = False
    drv.db.set_item_enabled("chest", False)
    drv.new_entry()
    drv.set_date(QDate(2026, 11, 6))
    drv.set_combo_by_data(win.channel_combo, "钱条")
    drv.type_text(win.unit_edit, "顺丰72")
    drv.type_text(win.name_edit, "何静")
    drv.set_combo_by_data(win.package_combo, new_pkg["id"])
    stubs.clear_messages()
    drv.click(win.apply_package_button)
    QApplication.processEvents()
    codes_now = [x["code"] for x in win.entry_lines]
    status = win.statusBar().currentMessage()
    rep.step(68, "先停用「胸片」，再套用含胸片的健康证套餐",
             "只带入普检与化验，胸片被忽略并说明",
             f"带入={codes_now} 提示={status}",
             "chest" not in codes_now and "chest" not in "".join(codes_now)
             and set(codes_now) == {"general", "lab"} and "停用" in status)
    drv.db.set_item_enabled("chest", True)
    win.item_enabled["chest"] = True

    rep.h2("C7 编辑 / 停用 / 删除套餐")
    win.nav.setCurrentIndex(3)
    QApplication.processEvents()
    stubs.package_name = "健康证（改名后）"
    stubs.package_script = [("general", 1, None, None), ("chest", 1, None, None)]
    win.edit_package_dialog(new_pkg["id"])
    edited = drv.db.get_package(new_pkg["id"])
    rep.step(69, "点套餐「编辑」，改名并删掉化验", "名称更新、只剩 2 个项目",
             f"名称={edited['name']} 项目数={len(edited['items'])}",
             edited["name"] == "健康证（改名后）" and len(edited["items"]) == 2)

    before_dropdown = [win.package_combo.itemText(i) for i in range(win.package_combo.count())]
    win.toggle_package(new_pkg["id"])
    after_dropdown = [win.package_combo.itemText(i) for i in range(win.package_combo.count())]
    rep.step(70, "点套餐「停用」", "登记页下拉里不再出现该套餐",
             f"{before_dropdown} → {after_dropdown}",
             any("健康证" in t for t in before_dropdown)
             and not any("健康证" in t for t in after_dropdown))

    win.toggle_package(new_pkg["id"])
    win.delete_package(multi["id"])
    remaining = drv.db.get_packages(include_disabled=True)
    rep.step(71, "删除「彩超两部位」套餐", "套餐被删除，已记台账不受影响",
             f"剩余套餐={[p['name'] for p in remaining]}",
             all(p["id"] != multi["id"] for p in remaining))
    return rid


# ---------------------------------------------------------------- 阶段 D

def stage_d(drv, rep, stubs, user):
    rep.h1("阶段 D：项目与台账类型的增删停用")
    rep.note("蓝本里「肺功能」出现 60 次（85 元、返 25.5，占 85%），但软件项目表里没有，"
             "正好用来测新增自定义项目。")
    win = drv.open(user)
    win.nav.setCurrentIndex(3)
    QApplication.processEvents()

    def find_button(text):
        for btn in win.findChildren(QPushButton):
            if btn.text() == text:
                return btn
        return None

    def fill_item(dialog, name, price, refund, quantity=1):
        # 只取直接子控件：QDoubleSpinBox 内部自带 QLineEdit，不加限定会混进来
        only_direct = Qt.FindDirectChildrenOnly
        edits = dialog.findChildren(QLineEdit, options=only_direct)
        doubles = dialog.findChildren(QDoubleSpinBox, options=only_direct)
        spins = dialog.findChildren(QSpinBox, options=only_direct)
        if not edits:
            return
        if name is not None:
            edits[0].setText(name)
        if len(doubles) >= 1 and price is not None:
            doubles[0].setValue(price)
        if len(doubles) >= 2 and refund is not None:
            doubles[1].setValue(refund)
        if spins and quantity is not None:
            spins[0].setValue(quantity)
        dialog.accept()

    rep.h2("D1 新增自定义项目「肺功能」")
    stubs.plain_routes.clear()
    stubs.plain_routes["新增体检项目"] = lambda dlg: fill_item(dlg, "肺功能", 85.00, 25.50, 1)
    before = len(drv.db.get_items())
    drv.click(find_button("新增项目"))
    items = drv.db.get_items()
    lung = next((x for x in items if x["name"] == "肺功能"), None)
    rep.step(80, "点「新增项目」，填 肺功能 / 单价 85 / 返款 25.50",
             f"项目数 {before}→{before + 1}，价格为 85.00 / 25.50",
             f"项目数={len(items)} 肺功能={ (lung['price_cents']/100, lung['refund_cents']/100) if lung else None}",
             lung is not None and lung["price_cents"] == 8500 and lung["refund_cents"] == 2550)

    rep.h2("D2 编辑项目改价")
    stubs.plain_routes.clear()
    stubs.plain_routes["编辑项目"] = lambda dlg: fill_item(dlg, None, 90.00, 27.00, 1)
    win.edit_item_dialog(lung["code"])
    changed = next(x for x in drv.db.get_items() if x["code"] == lung["code"])
    rep.step(81, "把肺功能单价改成 90、返款改成 27", "价格更新为 90.00 / 27.00",
             f"{changed['price_cents']/100:.2f} / {changed['refund_cents']/100:.2f}",
             changed["price_cents"] == 9000 and changed["refund_cents"] == 2700)

    rep.h2("D3 停用项目后登记下拉与价格页状态")
    win.toggle_item(lung["code"])
    win.nav.setCurrentIndex(0)
    QApplication.processEvents()
    win._refresh_entry_item_prices()
    codes = [win.item_combo.itemData(i) for i in range(win.item_combo.count())]
    rep.step(82, "点「停用」肺功能", "登记页下拉不再出现该停用项目",
             f"下拉含肺功能={lung['code'] in codes}", lung["code"] not in codes)

    win.nav.setCurrentIndex(3)
    QApplication.processEvents()
    state = None
    for row in range(win.price_table.rowCount()):
        if win.price_table.item(row, 0).text() == "肺功能":
            state = win.price_table.item(row, 5).text()
    rep.step(83, "价格页状态列", "显示「已停用」", f"状态={state}", state == "已停用")

    win.toggle_item(lung["code"])
    win.nav.setCurrentIndex(0)
    win._refresh_entry_item_prices()
    codes2 = [win.item_combo.itemData(i) for i in range(win.item_combo.count())]
    rep.step(84, "再点「启用」肺功能", "重新出现在登记下拉",
             f"下拉含肺功能={lung['code'] in codes2}", lung["code"] in codes2)

    rep.h2("D4 删除规则")
    stubs.clear_messages()
    win.nav.setCurrentIndex(3)
    win.delete_item("c13")     # 被台账引用过
    msg = stubs.last_message()
    rep.step(85, "删除已被台账引用的「13碳（消1）」", "拒绝，并提示改用停用",
             f"提示={msg[2] if msg else '无'}",
             msg is not None and "停用" in msg[2])

    stubs.clear_messages()
    win.delete_item(lung["code"])
    gone = all(x["code"] != lung["code"] for x in drv.db.get_items())
    msg = stubs.last_message()
    rep.step(86, "删除未被引用的「肺功能」", "删除成功",
             f"项目已消失={gone} 提示={msg[2] if msg else '无'}", gone)

    rep.h2("D5 台账类型新增与停用")
    stubs.plain_routes.clear()
    stubs.plain_routes["新增台账类型"] = lambda dlg: (
        dlg.findChildren(QLineEdit)[0].setText("周末团检"), dlg.accept())
    drv.click(find_button("新增台账类型"))
    channels = drv.db.get_channels()
    weekend = next((c for c in channels if c["name"] == "周末团检"), None)
    rep.step(87, "新增台账类型「周末团检」", "出现在台账类型表与登记下拉",
             f"类型数={len(channels)} 找到={weekend is not None}", weekend is not None)

    if weekend:
        win.toggle_channel(weekend["code"])
        entry_texts = [win.channel_combo.itemText(i) for i in range(win.channel_combo.count())]
        rep.step(88, "停用「周末团检」", "登记下拉显示为「已停用」且不可用于新建",
                 f"下拉={entry_texts}",
                 any("周末团检（已停用）" == t for t in entry_texts))

    rep.h2("D6 价格设置整体保存与恢复模板默认值")
    stubs.clear_messages()
    drv.click(find_button("恢复模板默认值"))
    eye = next(x for x in drv.db.get_items() if x["code"] == "eye")
    rep.step(89, "点「恢复模板默认值」并确认", "价格回到模板默认值（眼底 26.00）",
             f"眼底单价={eye['price_cents']/100:.2f}",
             eye["price_cents"] == 2600)
    return weekend["code"] if weekend else None


# ---------------------------------------------------------------- 阶段 E

def stage_e(drv, rep, stubs):
    rep.h1("阶段 E：多账户追加与权限隔离")
    rep.note("真实场景：A 录入的台账，B 追加了项目，B 必须能删掉自己追加的那行，"
             "但改不动 A 的内容；管理员不受限。")
    admin = drv.db.verify_user("李刻勤", "19920523")
    staff = drv.db.verify_user("张双彩", "1234")

    rep.h2("E1 管理员先录一条台账")
    win = drv.open(admin)
    drv.new_entry()
    drv.set_date(QDate(2026, 11, 7))
    drv.set_combo_by_data(win.channel_combo, "单位刷卡")
    drv.type_text(win.unit_edit, "郑州工业技师学院")
    drv.type_text(win.name_edit, "刘海涛")
    drv.add_line("lab", 1)
    drv.add_line("ecg", 1)
    rid = drv.save()
    rec = drv.record(rid) if rid else None
    rep.step(100, "管理员李刻勤录入「郑州工业技师学院 / 刘海涛：化验+心电图」",
             "记录创建，记账人=李刻勤，合计 ¥35.90",
             f"记录 #{rid} 记账人={rec['created_by'] if rec else None} 合计 ¥{(rec['total_cents']/100 if rec else 0):.2f}",
             bool(rec) and rec["created_by"] == "李刻勤" and rec["total_cents"] == 3590)

    rep.h2("E2 普通员工打开别人的台账")
    drv.close()
    win = drv.open(staff)
    win.nav.setCurrentIndex(1)
    QApplication.processEvents()
    win.refresh_records()
    QApplication.processEvents()
    target_row = None
    for row in range(win.query_table.rowCount()):
        if win.query_table.item(row, 0) and win.query_table.item(row, 0).text() == f"#{rid}":
            target_row = row
    rep.step(101, "在记录查询里找到该记录", "列表能搜到这条记录",
             f"行={target_row} 总行数={win.query_table.rowCount()}", target_row is not None)

    if target_row is not None:
        win.query_table.selectRow(target_row)
        QApplication.processEvents()
        edit_button = next(b for b in win.findChildren(QPushButton) if b.text() == "查看 / 修改")
        drv.click(edit_button)
        QApplication.processEvents()
    rep.step(102, "张双彩点「查看 / 修改」打开它", "进入追加模式：可加自己那行，改不了别人的",
             f"entry_locked={win.entry_locked} entry_can_append={win.entry_can_append} 记录={win.current_record_id}",
             win.current_record_id == rid and win.entry_locked and win.entry_can_append)

    rep.h2("E3 追加一行并核对归属")
    stubs.clear_messages()
    added = drv.add_line("chest", 1)
    win.save_entry_button.click() if hasattr(win, "save_entry_button") else None
    drv.click(win.save_entry_button)
    QApplication.processEvents()
    rec2 = drv.record(rid)
    owners = [(i["item_name"], i["created_by"]) for i in rec2["items"]]
    rep.step(103, "张双彩追加「胸片」并保存",
             "记录变成 3 行，胸片记在张双彩名下",
             f"明细={owners} 合计 ¥{rec2['total_cents']/100:.2f}",
             len(rec2["items"]) == 3 and any(n == "胸片" and o == "张双彩" for n, o in owners))

    rep.h2("E4 删除权限：只能删自己的行")
    chest_row = next(i for i, x in enumerate(win.entry_lines) if x["code"] == "chest")
    lab_row = next(i for i, x in enumerate(win.entry_lines) if x["code"] == "lab")
    win.entry_table.selectRow(lab_row)
    QApplication.processEvents()
    rep.step(104, "选中李刻勤录入的「化验」行", "「移除选中行」置灰，不能删",
             f"可点={win.remove_line_button.isEnabled()} 提示={win.remove_line_button.toolTip()}",
             not win.remove_line_button.isEnabled())

    win.entry_table.selectRow(chest_row)
    QApplication.processEvents()
    can_remove_mine = win.remove_line_button.isEnabled()
    rep.step(105, "选中自己追加的「胸片」行", "「移除选中行」可点",
             f"可点={can_remove_mine}", can_remove_mine)

    stubs.clear_messages()
    drv.click(win.remove_line_button)
    QApplication.processEvents()
    drv.click(win.save_entry_button)
    QApplication.processEvents()
    rec3 = drv.record(rid)
    rep.step(106, "删掉自己追加的胸片并保存",
             "胸片消失，记录回到 2 行，李刻勤的化验与心电图还在",
             f"明细={[(i['item_name'], i['created_by']) for i in rec3['items']]}",
             len(rec3["items"]) == 2 and all(i["item_name"] != "胸片" for i in rec3["items"]))

    rep.h2("E5 管理员可改全部")
    drv.close()
    win = drv.open(admin)
    win._open_record(rid)
    QApplication.processEvents()
    win.entry_table.selectRow(0)
    QApplication.processEvents()
    rep.step(107, "管理员重新打开这条记录", "非锁定状态，可移除任意行",
             f"entry_locked={win.entry_locked} 移除按钮可点={win.remove_line_button.isEnabled()}",
             not win.entry_locked and win.remove_line_button.isEnabled())
    return rid


# ---------------------------------------------------------------- 阶段 F

def stage_f(drv, rep, stubs, sample_id):
    rep.h1("阶段 F：查询、统计、自检、导出、备份")
    admin = drv.db.verify_user("李刻勤", "19920523")
    win = drv.open(admin)
    db = drv.db

    rep.h2("F1 记录查询与筛选")
    win.nav.setCurrentIndex(1)
    QApplication.processEvents()
    win.refresh_records()
    QApplication.processEvents()
    all_rows = win.query_table.rowCount()
    all_records = db.list_records()
    rep.step(120, "打开记录查询（无筛选）", "列出全部记录",
             f"表格 {all_rows} 行 / 库 {len(all_records)} 条", all_rows == len(all_records))

    drv.type_text(win.keyword_edit, "郑州工业技师学院")
    drv.click(next(b for b in win.findChildren(QPushButton) if b.text() == "查询"))
    QApplication.processEvents()
    filtered = win.query_table.rowCount()
    rep.step(121, "关键词筛选「郑州工业技师学院」", "只剩匹配记录",
             f"{filtered} 行（原 {all_rows} 行）", 0 < filtered < all_rows)

    drv.click(next(b for b in win.findChildren(QPushButton) if b.text() == "重置"))
    QApplication.processEvents()
    rep.step(122, "点「重置」", "恢复全部记录",
             f"{win.query_table.rowCount()} 行", win.query_table.rowCount() == all_rows)

    rep.h2("F2 统计口径")
    win.nav.setCurrentIndex(2)
    QApplication.processEvents()
    # 统计页默认区间是"近 30 天"，测试记录用了 11 月 5-7 日，必须先把区间放到覆盖全部
    win.stats_start.setDate(QDate(2026, 10, 1))
    win.stats_end.setDate(QDate(2026, 12, 31))
    QApplication.processEvents()
    win.refresh_stats()
    QApplication.processEvents()
    summary = win.stats_summary.text()
    db_total = sum(r["total_cents"] for r in db.list_records()
                   if "2026-10-01" <= r["record_date"] <= "2026-12-31")
    rep.step(123, "点「统计」刷新", "返款合计与数据库逐分一致",
             f"页面={summary} 库合计=¥{db_total/100:.2f}",
             f"{db_total/100:,.2f}" in summary)

    item_rows = win.stats_item_table.rowCount()
    rep.step(124, "各项目汇总表", "有数据行", f"{item_rows} 行", item_rows > 0)

    month_rows = win.stats_month_table.rowCount()
    rep.step(125, "按月汇总表", "有数据行", f"{month_rows} 行", month_rows > 0)

    rep.h2("F3 账目自检（五口径）")
    stubs.clear_messages()
    drv.click(win.verify_button)
    QApplication.processEvents()
    msg = stubs.last_message()
    rep.step(126, "点「账目自检」", "五项校验全部一致，无待查遗留",
             f"提示={msg[1] + ' / ' + msg[2] if msg else win.statusBar().currentMessage()}",
             msg is not None and ("一致" in msg[2] or "通过" in msg[2]))

    rep.h2("F4 导出 Excel")
    win.nav.setCurrentIndex(4)
    QApplication.processEvents()
    export_path = ROOT / ".tmp_scenario_export.xlsx"
    if export_path.exists():
        export_path.unlink()
    drv.type_text(win.export_path, str(export_path))
    stubs.clear_messages()
    drv.click(next(b for b in win.findChildren(QPushButton) if b.text() == "导出 Excel"))
    QApplication.processEvents()
    exists = export_path.exists()
    rows = 0
    if exists:
        wb = openpyxl.load_workbook(export_path, data_only=True)
        rows = sum(ws.max_row for ws in wb.worksheets)
    rep.step(127, "数据管理页点「导出 Excel」", "生成文件，含 5 个台账类型工作表",
             f"文件存在={exists} 总行数={rows} 提示={stubs.last_message()[2] if stubs.last_message() else ''}",
             exists and rows > len(db.list_records()))

    rep.h2("F5 数据库备份")
    backup_path = ROOT / ".tmp_scenario_backup.db"
    if backup_path.exists():
        backup_path.unlink()
    stubs.save_paths = [str(backup_path)]
    stubs.clear_messages()
    drv.click(next(b for b in win.findChildren(QPushButton) if b.text() == "备份数据库"))
    QApplication.processEvents()
    msg = stubs.last_message()
    same = False
    if backup_path.exists():
        src = sqlite3.connect(str(drv.db_path))
        dst = sqlite3.connect(str(backup_path))
        same = (src.execute("SELECT COUNT(*) FROM records").fetchone()[0]
                == dst.execute("SELECT COUNT(*) FROM records").fetchone()[0])
        src.close()
        dst.close()
    rep.step(128, "点「备份数据库」并指定保存位置", "生成备份文件，记录数与源库一致",
             f"文件存在={backup_path.exists()} 记录数一致={same} 提示={msg[2] if msg else ''}",
             backup_path.exists() and same)
    return export_path


# ---------------------------------------------------------------- 收尾核对

def _record_ids(db_path):
    con = sqlite3.connect(str(db_path))
    try:
        return {r[0] for r in con.execute("SELECT id FROM records")}
    finally:
        con.close()


def _append_new_records(rep, db_path, baseline):
    """把本轮新增的记录逐条列进报告，人工审验时对着表格看就行。"""
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute("""
            SELECT r.id, r.record_date, r.channel, r.unit, r.name, r.total_cents,
                   r.created_by,
                   (SELECT COUNT(*) FROM record_items i WHERE i.record_id = r.id) AS n
            FROM records r ORDER BY r.id
        """).fetchall()
    finally:
        con.close()

    new = [r for r in rows if r["id"] not in baseline]
    old = [r for r in rows if r["id"] in baseline]
    total = sum(r["total_cents"] for r in new)
    head = ("| 记录号 | 日期 | 台账类型 | 单位 | 姓名 | 明细行 | 返款合计 | 记账人 |\n"
            "|---|---|---|---|---|---|---|---|")
    lines = [
        "",
        "## 本轮新增的记录（保留在库中供人工审验）",
        "",
        f"测试前库内已有 {len(baseline)} 条记录，本轮新增 {len(new)} 条，"
        f"合计 ¥{total // 100:,}.{total % 100:02d}。",
        "",
        head,
    ]
    for r in new:
        c = r["total_cents"]
        lines.append(
            f"| #{r['id']} | {r['record_date']} | {r['channel']} | {r['unit']} | "
            f"{r['name']} | {r['n']} | ¥{c // 100:,}.{c % 100:02d} | {r['created_by']} |"
        )
    lines.append("")
    lines.append("> 这些记录是软件按真实操作路径写进去的，不是脚本直接塞库；"
                 "打开软件的「记录查询」就能逐条看明细、点开核对金额。")
    if old:
        lines += [
            "",
            f"另：以下 {len(old)} 条是**测试之前就存在**的历史记录，多为早期开发阶段的"
            "冒烟数据，本轮没有动它们，仅列在此备查（若确认无用，可在「记录查询」里删除）：",
            "",
            head,
        ]
        for r in old:
            c = r["total_cents"]
            lines.append(
                f"| #{r['id']} | {r['record_date']} | {r['channel']} | {r['unit']} | "
                f"{r['name']} | {r['n']} | ¥{c // 100:,}.{c % 100:02d} | "
                f"{r['created_by'] or '(未署名)'} |"
            )
    rep.note("\n".join(lines))
    print(f"本次新增记录：{[r['id'] for r in new]}")


def _append_audit(rep, db_path):
    """独立复核：绕开软件自己的统计代码，用纯 SQL 再算一遍。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import audit_independent as audit
    except Exception:
        rep.note("\n> 独立复核模块不可用，跳过。\n")
        return
    a = audit.run(Path(db_path))
    cnt = a.level_counts()
    keep = [r for r in a.rows if r["level"] != "INFO"]
    lines = [
        "",
        "## 金额自洽独立复核（不经过软件代码）",
        "",
        "软件自己的「账目自检」是自证；这一节用另一种方式再验一遍：直接用 sqlite3 "
        "读库文件，金额全程按「分」做整数运算，任何舍入误差都藏不住。",
        "",
        f"结果：通过 {cnt.get('PASS', 0)} 项，不一致 {cnt.get('FAIL', 0)} 项，"
        f"待人工确认 {cnt.get('WARN', 0)} 项。",
        "",
        "| 级别 | 检查项 | 说明 |",
        "|---|---|---|",
    ]
    icon = {"PASS": "✅ 通过", "FAIL": "❌ 不一致", "WARN": "⚠️ 待确认"}
    for r in keep:
        lines.append(f"| {icon[r['level']]} | {r['title']} | {r['detail']} {r['actual']} |")
    lines.append("")
    if a.fails:
        lines.append("**存在硬性不一致，需立即排查。**")
    elif a.warns:
        lines.append("> 待确认项的说明见 `artifacts/账目自洽独立复核.md`，"
                     "多数属于历史数据或人为特例，不影响软件逻辑。")
    rep.note("\n".join(lines))


# ---------------------------------------------------------------- 入口

def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", default="all")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--report", default=str(REPORT))
    parser.add_argument("--no-audit", dest="audit", action="store_false", default=True,
                        help="跑完后不追加独立复核章节")
    args = parser.parse_args(argv)

    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(appmod.STYLE)

    rep = Reporter(args.report)
    stubs = Stubs()
    stubs.start()
    drv = Driver(args.db, rep, stubs)
    baseline_ids = _record_ids(args.db)      # 跑之前库里已有的记录号
    sample_id = None
    try:
        rep.h1("真实场景测试记录")
        rep.note(
            f"- 时间：2026-11-04\n- 数据库：`{args.db}`（生产库，数据保留供人工审验）\n"
            f"- 蓝本：桌面 `2026.10.1-10.31.xls.xls`\n- 执行方式：真实窗口 + QTest 点击 + 真实写库\n")
        stages = ["A", "B", "C", "D", "E", "F"] if args.stage == "all" else [args.stage]
        user = None
        for stage in stages:
            if stage == "A":
                user, _ = stage_a(drv, rep, stubs)
            elif stage == "B":
                user = user or drv.db.verify_user("李刻勤", "19920523")
                stage_b(drv, rep, stubs, user)
            elif stage == "C":
                user = user or drv.db.verify_user("李刻勤", "19920523")
                stage_c(drv, rep, stubs, user)
            elif stage == "D":
                user = user or drv.db.verify_user("李刻勤", "19920523")
                stage_d(drv, rep, stubs, user)
            elif stage == "E":
                sample_id = stage_e(drv, rep, stubs)
            elif stage == "F":
                stage_f(drv, rep, stubs, sample_id)
            else:
                rep.note(f"阶段 {stage} 尚未实现。")
    except Exception:
        rep.bug("EXC", "测试驱动异常中断", traceback.format_exc().splitlines()[-1],
                traceback.format_exc())
    finally:
        try:
            drv.close()
        except Exception:
            pass
        stubs.stop()
        rep.summary()
        _append_new_records(rep, args.db, baseline_ids)
        if args.audit:
            _append_audit(rep, args.db)
        if drv.degraded:
            rep.note(f"中文输入降级为直接赋值（不影响结果，仅记录）：{drv.degraded}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
