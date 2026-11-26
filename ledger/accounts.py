"""登录与账户管理对话框。

账户规则：账户名为 2-10 个纯汉字，密码为 4-12 位纯数字。
首个创建的账户自动成为管理员；管理员可新增账户、重置密码、删除账户。
"""

from PySide6.QtCore import QRegularExpression, Qt
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .constants import APP_VERSION
from .database import validate_password, validate_username

# 左侧品牌区的三条说明：只写软件真做得到的事，不写口号。
# 每条控制在 14 字以内——左栏宽 288px、字号 13px，约 18 字/行，
# 超了就会折成「…可查」这种只剩两三个字的孤行，很难看。
BRAND_POINTS = (
    "每笔台账记到人，改动可查",
    "数量 × 返款自动算，超价拦下",
    "按项目、按月对账，可导出 Excel",
)


def _warn(parent, title, text):
    """统一的告警入口。

    单独抽出来是为了可测：``QMessageBox.warning`` 是 C++ 静态方法，
    ``unittest.mock`` 无法替换（PySide6 的类型对象不允许 setattr），
    测试只能打桩本模块的这个函数。
    """
    QMessageBox.warning(parent, title, text)


def _info(parent, title, text):
    """统一的信息弹窗入口，同样是为了可测（原因见 _warn）。"""
    QMessageBox.information(parent, title, text)


def _password_edit(placeholder="4-12 位纯数字"):
    edit = QLineEdit()
    edit.setEchoMode(QLineEdit.Password)
    edit.setPlaceholderText(placeholder)
    edit.setMaxLength(12)
    edit.setValidator(QRegularExpressionValidator(QRegularExpression(r"\d{0,12}")))
    return edit


def _name_edit(placeholder="2-10 个汉字，例如：张三"):
    edit = QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setMaxLength(10)
    return edit


class LoginDialog(QDialog):
    """启动登录框；数据库无账户时自动切换为“创建管理员”模式。

    版式是左右分栏的一张卡片：左侧深藏蓝品牌区（logo、院名、三条能力说明、
    版本号），右侧登录表单。对外属性（user / first_run / name_edit /
    password_edit / confirm_edit）与登录流程与旧版完全一致，改动只在布局，
    所以既有测试与场景脚本不受影响。
    """

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.user = None
        self.first_run = db.user_count() == 0
        self.setWindowTitle("账户登录 - 体检中心收费台账")
        self.setModal(True)
        self.setFixedWidth(700)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("loginCard")
        outer.addWidget(card)

        row = QHBoxLayout(card)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self._build_brand(), 0)
        row.addWidget(self._build_form(), 1)
        self.name_edit.setFocus()

    # ---- 左：深藏蓝品牌区 ----
    def _build_brand(self):
        brand = QFrame()
        brand.setObjectName("loginBrand")
        brand.setFixedWidth(288)
        lay = QVBoxLayout(brand)
        lay.setContentsMargins(26, 30, 24, 22)
        lay.setSpacing(0)

        logo = QLabel("医")
        logo.setObjectName("loginBrandLogo")
        logo.setFixedSize(44, 44)
        logo.setAlignment(Qt.AlignCenter)
        lay.addWidget(logo, 0, Qt.AlignLeft)

        lay.addSpacing(26)
        title = QLabel("健康管理中心")
        title.setObjectName("loginBrandTitle")
        lay.addWidget(title)
        lay.addSpacing(6)
        subtitle = QLabel("台账系统")
        subtitle.setObjectName("loginBrandSub")
        lay.addWidget(subtitle)

        lay.addSpacing(28)
        for point in BRAND_POINTS:
            # 行首用 • 而不是 ✓：微软雅黑在部分环境没有 U+2713 的字形，
            # 会退化成方框（实测 offscreen 下必现），bullet 则是必备字符。
            line = QLabel(f"•   {point}")
            line.setObjectName("loginBrandPoint")
            line.setWordWrap(True)
            lay.addWidget(line)
            lay.addSpacing(9)

        lay.addStretch(1)
        foot = QLabel(f"本地存储 · 数据不出内网 · v{APP_VERSION}")
        foot.setObjectName("loginBrandFoot")
        lay.addWidget(foot)
        return brand

    # ---- 右：登录表单 ----
    def _build_form(self):
        right = QWidget()
        lay = QVBoxLayout(right)
        lay.setContentsMargins(32, 30, 32, 22)
        lay.setSpacing(0)

        welcome = QLabel("首次使用，请创建管理员" if self.first_run else "欢迎回来")
        welcome.setObjectName("loginWelcome")
        lay.addWidget(welcome)
        lay.addSpacing(6)
        welcome_sub = QLabel(
            "首个账户自动成为管理员，之后可在此新增同事账户"
            if self.first_run else "请使用院里分配的账户登录")
        welcome_sub.setObjectName("loginWelcomeSub")
        welcome_sub.setWordWrap(True)
        lay.addWidget(welcome_sub)

        lay.addSpacing(20)
        lay.addWidget(self._field_label("账户名"))
        lay.addSpacing(6)
        self.name_edit = _name_edit()
        lay.addWidget(self.name_edit)

        lay.addSpacing(14)
        lay.addWidget(self._field_label("密码"))
        lay.addSpacing(6)
        self.password_edit = _password_edit()
        self.password_edit.returnPressed.connect(self._on_accept)
        lay.addWidget(self.password_edit)

        self.confirm_edit = None
        if self.first_run:
            lay.addSpacing(14)
            lay.addWidget(self._field_label("确认密码"))
            lay.addSpacing(6)
            self.confirm_edit = _password_edit("再次输入密码")
            self.confirm_edit.returnPressed.connect(self._on_accept)
            lay.addWidget(self.confirm_edit)

        lay.addSpacing(22)
        submit = QPushButton("创建并登录" if self.first_run else "登录")
        submit.setObjectName("loginButton")
        submit.setCursor(Qt.PointingHandCursor)
        submit.setDefault(True)
        submit.clicked.connect(self._on_accept)
        lay.addWidget(submit)

        lay.addSpacing(14)
        hint = QLabel("账户名为 2-10 个汉字，密码为 4-12 位数字。"
                      "忘记密码请联系管理员重置，不可自助找回。")
        hint.setObjectName("loginHintBox")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        lay.addSpacing(12)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        note = QLabel("登录信息仅保存在本机数据库，不上传网络")
        note.setObjectName("loginFootNote")
        bottom.addWidget(note)
        bottom.addStretch(1)
        quit_button = QPushButton("退出")
        quit_button.setObjectName("loginQuietButton")
        quit_button.setCursor(Qt.PointingHandCursor)
        quit_button.clicked.connect(self.reject)
        bottom.addWidget(quit_button)
        lay.addLayout(bottom)
        return right

    @staticmethod
    def _field_label(text):
        label = QLabel(text)
        label.setObjectName("loginFieldLabel")
        return label

    def _on_accept(self):
        try:
            if self.first_run:
                name = validate_username(self.name_edit.text())
                password = validate_password(self.password_edit.text())
                if password != self.confirm_edit.text().strip():
                    raise ValueError("两次输入的密码不一致。")
                self.db.create_user(name, password)
            user = self.db.verify_user(self.name_edit.text(), self.password_edit.text())
            if user is None:
                _warn(self, "登录失败", "账户名或密码不正确，请核对后重新输入。")
                return
            self.user = user
            self.accept()
        except ValueError as exc:
            _warn(self, "无法登录", str(exc))


class AccountManagerDialog(QDialog):
    """账户管理：管理员可新增/重置/删除账户；所有人可修改自己的密码。"""

    def __init__(self, db, current_user, parent=None):
        super().__init__(parent)
        self.db = db
        self.current_user = current_user
        self.setWindowTitle("账户管理")
        self.setModal(True)
        self.setMinimumSize(520, 380)
        layout = QVBoxLayout(self)

        is_admin = bool(current_user.get("is_admin"))
        layout.addWidget(QLabel(
            f'当前登录：{current_user["name"]}（{"管理员" if is_admin else "普通账户"}）'
        ))

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(("账户（姓名）", "角色", "创建时间"))
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        if is_admin:
            add_button = QPushButton("新增账户")
            add_button.clicked.connect(self.add_user)
            reset_button = QPushButton("重置选中账户密码")
            reset_button.clicked.connect(self.reset_password)
            delete_button = QPushButton("删除选中账户")
            delete_button.setObjectName("dangerButton")
            delete_button.clicked.connect(self.delete_user)
            buttons.addWidget(add_button)
            buttons.addWidget(reset_button)
            buttons.addWidget(delete_button)
        my_password_button = QPushButton("修改我的密码")
        my_password_button.clicked.connect(self.change_my_password)
        buttons.addWidget(my_password_button)
        buttons.addStretch()
        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.accept)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        self.reload()

    def reload(self):
        users = self.db.get_users()
        self._users = users
        self.table.setRowCount(len(users))
        for row, user in enumerate(users):
            name_item = QTableWidgetItem(user["name"])
            role_item = QTableWidgetItem("管理员" if user["is_admin"] else "普通账户")
            time_item = QTableWidgetItem(str(user["created_at"])[:19])
            role_item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, role_item)
            self.table.setItem(row, 2, time_item)

    def _selected_user(self):
        row = self.table.currentRow()
        if row < 0:
            _info(self, "未选择账户", "请先在账户列表中选中需要操作的账户。")
            return None
        return self._users[row]

    def add_user(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("新增账户")
        form = QFormLayout(dialog)
        name_edit = _name_edit()
        password_edit = _password_edit()
        form.addRow("账户（姓名）", name_edit)
        form.addRow("密码（数字）", password_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("添加")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() == QDialog.Accepted:
            try:
                self.db.create_user(name_edit.text(), password_edit.text())
                self.reload()
                _info(self, "账户已创建",
                      f"账户「{name_edit.text().strip()}」已创建成功。\n"
                      "请提醒该用户首次登录后修改初始密码。")
            except ValueError as exc:
                _warn(self, "账户创建未完成", str(exc))

    def reset_password(self):
        user = self._selected_user()
        if user is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f'重置密码 - {user["name"]}')
        form = QFormLayout(dialog)
        password_edit = _password_edit()
        form.addRow("新密码（数字）", password_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("重置")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() == QDialog.Accepted:
            try:
                self.db.set_user_password(user["id"], password_edit.text())
                _info(self, "密码已重置",
                      f"账户「{user['name']}」的密码已重置为初始密码。\n"
                      "请提醒该用户登录后立即修改密码。")
            except ValueError as exc:
                _warn(self, "密码重置未完成", str(exc))

    def delete_user(self):
        user = self._selected_user()
        if user is None:
            return
        if user["id"] == self.current_user["id"]:
            _warn(self, "删除未执行", "无法删除当前正在登录的账户。")
            return
        answer = QMessageBox.question(
            self, "删除确认",
            f"即将删除账户「{user['name']}」。\n\n"
            "该账户登记过的历史台账仍会保留其姓名，但该账户将无法再登录系统。\n\n确定继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self.db.delete_user(user["id"])
            self.reload()
        except ValueError as exc:
            _warn(self, "删除未执行", str(exc))

    def change_my_password(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("修改我的密码")
        form = QFormLayout(dialog)
        old_edit = _password_edit("当前密码")
        new_edit = _password_edit("新密码（4-12 位数字）")
        form.addRow("当前密码", old_edit)
        form.addRow("新密码", new_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("修改")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() == QDialog.Accepted:
            if self.db.verify_user(self.current_user["name"], old_edit.text()) is None:
                _warn(self, "密码修改未完成", "当前密码不正确，请重新输入。")
                return
            try:
                self.db.set_user_password(self.current_user["id"], new_edit.text())
                _info(self, "密码修改成功", "密码已修改，下次登录请使用新密码。")
            except ValueError as exc:
                _warn(self, "密码修改未完成", str(exc))
