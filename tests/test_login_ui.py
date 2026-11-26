# -*- coding: utf-8 -*-
"""登录与账户管理的自动化断言（v1.10 补）。

为什么单独补这一组：登录页是全项目覆盖率最低的模块（改版前 8%），而它恰好是
用户每天看到的第一屏，也是唯一"出错就进不了系统"的地方。之前只有人工场景脚本
走过三条登录路径，没有断言。

覆盖范围：
* 正常登录、密码错误、账户不存在、密码框遮罩、回车提交；
* 首次运行创建管理员、两次密码不一致、账户名/密码不合规；
* 版式关键点（品牌区 288px、三条说明不折行、版本号、不含无法渲染的 ✓）；
* 账户管理页的管理员 / 普通账户两种视图。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QLabel,
    QLineEdit,
    QPushButton,
)

import app as appmod
from ledger import accounts
from ledger.accounts import BRAND_POINTS, AccountManagerDialog, LoginDialog
from ledger.constants import APP_VERSION
from ledger.database import Database


class _QtCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # 应用级样式表会 repolish 所有存活控件，全量跑时重复设置会卡几分钟，
        # 所以整个进程只设一次（与其它 UI 测试同一约定）。
        if cls.app.styleSheet() != appmod.STYLE:
            cls.app.setStyle("Fusion")
            cls.app.setStyleSheet(appmod.STYLE)
        # 必须加载生产字体：不加载时 "Microsoft YaHei" 会回退到 Sans Serif，
        # 同样 13px 的文字度量比真实环境宽 28%（实测 247px vs 192px），
        # 折行断言就会在测试里误报。结束后还原，避免影响后续用例的几何断言。
        cls._old_font = cls.app.font()
        appmod.configure_font(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.app.setFont(cls._old_font)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "login.db")

    def tearDown(self):
        self.temp.cleanup()

    def _dialog(self, first_run=False):
        if not first_run:
            self.db.create_user("张三", "1234")
        dialog = LoginDialog(self.db)
        dialog.show()
        for _ in range(3):
            self.app.processEvents()
        return dialog


class LoginDialogTests(_QtCase):
    def test_password_field_is_masked(self):
        dialog = self._dialog()
        self.assertEqual(dialog.password_edit.echoMode(), QLineEdit.Password)
        dialog.close()

    def test_normal_login_sets_user(self):
        dialog = self._dialog()
        self.assertFalse(dialog.first_run)
        dialog.name_edit.setText("张三")
        dialog.password_edit.setText("1234")
        dialog._on_accept()
        self.assertIsNotNone(dialog.user)
        self.assertEqual(dialog.user["name"], "张三")
        self.assertEqual(dialog.result(), QDialog.Accepted)
        dialog.close()

    def test_wrong_password_warns_and_stays_on_dialog(self):
        dialog = self._dialog()
        dialog.name_edit.setText("张三")
        dialog.password_edit.setText("9999")
        with mock.patch.object(accounts, "_warn") as warn:
            dialog._on_accept()
        self.assertIsNone(dialog.user)
        self.assertNotEqual(dialog.result(), QDialog.Accepted)
        self.assertEqual(warn.call_count, 1)
        self.assertIn("不正确", warn.call_args[0][2])
        dialog.close()

    def test_unknown_account_warns(self):
        dialog = self._dialog()
        dialog.name_edit.setText("李四")
        dialog.password_edit.setText("1234")
        with mock.patch.object(accounts, "_warn") as warn:
            dialog._on_accept()
        self.assertIsNone(dialog.user)
        self.assertEqual(warn.call_count, 1)
        dialog.close()

    def test_enter_key_submits(self):
        dialog = self._dialog()
        dialog.name_edit.setText("张三")
        dialog.password_edit.setText("1234")
        dialog.password_edit.returnPressed.emit()
        self.assertIsNotNone(dialog.user)
        dialog.close()

    def test_confirm_field_absent_on_normal_login(self):
        dialog = self._dialog()
        self.assertIsNone(dialog.confirm_edit)
        dialog.close()

    def test_first_run_has_confirm_field_and_creates_admin(self):
        dialog = self._dialog(first_run=True)
        self.assertTrue(dialog.first_run)
        self.assertIsNotNone(dialog.confirm_edit)
        dialog.name_edit.setText("王管理")
        dialog.password_edit.setText("8888")
        dialog.confirm_edit.setText("8888")
        dialog._on_accept()
        self.assertIsNotNone(dialog.user)
        self.assertTrue(dialog.user["is_admin"], "首个账户必须自动成为管理员")
        self.assertEqual(self.db.user_count(), 1)
        dialog.close()

    def test_first_run_password_mismatch_blocks_creation(self):
        dialog = self._dialog(first_run=True)
        dialog.name_edit.setText("王管理")
        dialog.password_edit.setText("8888")
        dialog.confirm_edit.setText("8889")
        with mock.patch.object(accounts, "_warn") as warn:
            dialog._on_accept()
        self.assertIsNone(dialog.user)
        self.assertIn("不一致", warn.call_args[0][2])
        self.assertEqual(self.db.user_count(), 0, "密码不一致不能落库")
        dialog.close()

    def test_invalid_name_is_rejected(self):
        dialog = self._dialog(first_run=True)
        dialog.name_edit.setText("ab")
        dialog.password_edit.setText("8888")
        dialog.confirm_edit.setText("8888")
        with mock.patch.object(accounts, "_warn") as warn:
            dialog._on_accept()
        self.assertIsNone(dialog.user)
        self.assertIn("汉字", warn.call_args[0][2])
        self.assertEqual(self.db.user_count(), 0)
        dialog.close()

    def test_invalid_password_is_rejected(self):
        dialog = self._dialog(first_run=True)
        dialog.name_edit.setText("王管理")
        dialog.password_edit.setText("12")
        dialog.confirm_edit.setText("12")
        with mock.patch.object(accounts, "_warn") as warn:
            dialog._on_accept()
        self.assertIsNone(dialog.user)
        self.assertIn("密码", warn.call_args[0][2])
        self.assertEqual(self.db.user_count(), 0)
        dialog.close()


class LoginLayoutTests(_QtCase):
    """版式断言：这几个点在改版时最容易悄悄坏掉（裁切、缺字形、宽度失衡）。"""

    def _brand(self, dialog):
        frames = [w for w in dialog.findChildren(QFrame) if w.objectName() == "loginBrand"]
        self.assertEqual(len(frames), 1, "品牌区应存在且唯一")
        return frames[0]

    def test_brand_width_is_288(self):
        dialog = self._dialog()
        self.assertEqual(self._brand(dialog).width(), 288, "左栏变宽会挤压右侧表单")
        dialog.close()

    def test_brand_foot_contains_version(self):
        dialog = self._dialog()
        foot = [w for w in dialog.findChildren(QLabel) if w.objectName() == "loginBrandFoot"]
        self.assertEqual(len(foot), 1)
        self.assertIn(APP_VERSION, foot[0].text())
        dialog.close()

    def test_three_brand_points_render_on_one_line_each(self):
        dialog = self._dialog()
        points = [w for w in dialog.findChildren(QLabel) if w.objectName() == "loginBrandPoint"]
        self.assertEqual(len(points), len(BRAND_POINTS))
        for label in points:
            need = label.fontMetrics().horizontalAdvance(label.text())
            self.assertLessEqual(
                need, label.width(),
                f"说明文字在 288px 左栏里折行了：「{label.text()}」需 {need}px / 实得 {label.width()}px")
        dialog.close()

    def test_no_unsupported_check_glyph(self):
        """U+2713 在微软雅黑上渲染成方框，行首必须用 •。"""
        dialog = self._dialog()
        offenders = [label.text() for label in dialog.findChildren(QLabel) if "✓" in label.text()]
        self.assertEqual(offenders, [], "含无法渲染的字符")
        dialog.close()

    def test_dialog_width_is_700(self):
        dialog = self._dialog()
        self.assertEqual(dialog.width(), 700)
        dialog.close()

    def test_submit_button_text_and_object_name(self):
        dialog = self._dialog()
        buttons = [b for b in dialog.findChildren(QPushButton)
                   if b.objectName() == "loginButton"]
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0].text(), "登录")
        dialog.close()

    def test_first_run_welcome_text_and_button(self):
        dialog = self._dialog(first_run=True)
        welcomes = [label.text() for label in dialog.findChildren(QLabel)
                    if label.objectName() == "loginWelcome"]
        self.assertEqual(welcomes, ["首次使用，请创建管理员"])
        buttons = [b for b in dialog.findChildren(QPushButton)
                   if b.objectName() == "loginButton"]
        self.assertEqual(buttons[0].text(), "创建并登录")
        dialog.close()

    def test_quit_button_rejects(self):
        dialog = self._dialog()
        quit_buttons = [b for b in dialog.findChildren(QPushButton)
                        if b.objectName() == "loginQuietButton"]
        self.assertEqual(len(quit_buttons), 1)
        quit_buttons[0].click()
        self.assertEqual(dialog.result(), QDialog.Rejected)
        dialog.close()


class AccountManagerTests(_QtCase):
    def test_admin_view_has_management_buttons(self):
        self.db.create_user("李管理", "1234")
        self.db.create_user("张前台", "1234")
        admin = next(u for u in self.db.get_users() if u["name"] == "李管理")
        dialog = AccountManagerDialog(self.db, admin)
        texts = {b.text() for b in dialog.findChildren(QPushButton)}
        self.assertIn("新增账户", texts)
        self.assertIn("重置选中账户密码", texts)
        self.assertIn("删除选中账户", texts)
        self.assertEqual(dialog.table.rowCount(), 2)
        roles = {dialog.table.item(r, 1).text() for r in range(2)}
        self.assertIn("管理员", roles)
        self.assertIn("普通账户", roles)
        dialog.close()

    def test_normal_user_has_no_admin_buttons(self):
        self.db.create_user("李管理", "1234")
        self.db.create_user("张前台", "1234")
        staff = next(u for u in self.db.get_users() if u["name"] == "张前台")
        dialog = AccountManagerDialog(self.db, staff)
        texts = {b.text() for b in dialog.findChildren(QPushButton)}
        self.assertNotIn("新增账户", texts)
        self.assertNotIn("删除选中账户", texts)
        self.assertIn("修改我的密码", texts)
        dialog.close()


if __name__ == "__main__":
    unittest.main()
