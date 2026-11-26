import sqlite3
import sys
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QDate,
    QEvent,
    QModelIndex,
    QSignalBlocker,
    Qt,
    QTimer,
    QUrl,
)
from PySide6.QtGui import QColor, QDesktopServices, QDoubleValidator, QFont, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QComboBox,
    QCompleter,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .accounts import AccountManagerDialog, LoginDialog
from .backup import backup_directory, latest_backup, list_backups
from .constants import APP_NAME, APP_VERSION, CHANNELS
from .database import (
    Database,
    LossError,
    charge_from_lines,
    line_charge_cents,
    line_final_cents,
)
from .entry_draft import EntryDraft
from .units import search_text

# 注意：不要在这里导入 .exporter。它会把 openpyxl 一起拉进来（约 1.8 秒），
# 而导出只在用户点按钮时才需要。两处导出函数里各自按需导入。


def money(cents):
    return f"¥{cents / 100:,.2f}"


# --- v2 精修：视觉常量 -------------------------------------------------------
# 色值唯一真源是 artifacts/UI方案/v2-藏蓝精修/theme.tokens.json。
# 这里只放「Qt 代码必须用 QColor/QFont 设置、QSS 管不到」的几项：
# 表格单元格的字体与对齐、状态提示前景色。tools/build_qss.py 会校验它们不漂移。
MONEY_FONT = QFont("Consolas")
MONEY_FONT.setPointSize(10)
TABLE_ROW_HEIGHT = 34
TEXT_DISABLED = "#5E6C80"
STATUS_PENDING = "#A9640A"
STATUS_OK = "#16724A"
STATUS_DANGER = "#A32A22"
SURFACE = "#FFFFFF"
TEXT_PRIMARY = "#0F1B2B"
LINE_BADGE = "#CFE0EF"
HOVER_BG = "#EEF4FA"
SELECTED_BG = "#EDF3F9"
PRIMARY_DARK = "#1B4368"

# 补全弹窗是独立顶层窗口，吃不到主窗口 QSS，必须自带样式。
# 色值同样取自 token，避免主窗口换色后弹窗还留着旧色。
POPUP_QSS = (
    "QAbstractItemView{background:" + SURFACE + ";border:1px solid " + LINE_BADGE + ";"
    "border-radius:8px;padding:4px;outline:none;"
    'font-family:"Microsoft YaHei","微软雅黑";font-size:13px;color:' + TEXT_PRIMARY + ';}'
    "QAbstractItemView::item{padding:6px 10px;border-radius:6px;min-height:30px;}"
    "QAbstractItemView::item:hover{background:" + HOVER_BG + ";}"
    "QAbstractItemView::item:selected{background:" + SELECTED_BG + ";color:" + PRIMARY_DARK + ";}"
)


def money_item(value, *, center=False, disabled=False):
    """金额/数量单元格：等宽数字、右对齐，让一列小数点能竖着比大小。

    Args:
        value: 已格式化的显示文本。
        center: 少数列（如统计页数量）历史上居中，保留该选项避免改动语义。
        disabled: 他人录入的只读行，用统一禁用灰。

    Returns:
        配置好字体、对齐与前景色的 QTableWidgetItem。
    """
    item = QTableWidgetItem(value)
    item.setFont(MONEY_FONT)
    item.setTextAlignment(Qt.AlignCenter if center else (Qt.AlignRight | Qt.AlignVCenter))
    if disabled:
        item.setForeground(QColor(TEXT_DISABLED))
    return item


def cents(value):
    """元 → 分。用 Decimal 走十进制，避免 0.29 这类值在二进制浮点里少 1 分。"""
    try:
        amount = Decimal(str(value)) * 100
    except (InvalidOperation, ValueError):
        return 0
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def asset_path(name):
    """兼容源码运行与 PyInstaller onefile 打包的资源路径。"""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "assets" / name


class TodayJumpDateEdit(QDateEdit):
    """带日历弹层的日期框：弹层默认显示当前月份，并提供「今天」快捷按钮。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setCalendarPopup(True)
        self._add_today_button()

    def _add_today_button(self):
        calendar = self.calendarWidget()
        nav = calendar.findChild(QWidget, "qt_calendar_navigationbar") if calendar else None
        if nav is None or nav.layout() is None:
            return
        button = QPushButton("今天", nav)
        button.setObjectName("todayButton")
        button.setCursor(Qt.PointingHandCursor)
        button.setFixedHeight(22)
        button.clicked.connect(self._select_today)
        nav.layout().addWidget(button)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        # 弹层打开后把显示页切到当前月份（只改视图，不改已填的日期值）
        QTimer.singleShot(0, self._show_current_month)

    def _show_current_month(self):
        calendar = self.calendarWidget()
        if calendar is not None and calendar.isVisible():
            today = QDate.currentDate()
            calendar.setCurrentPage(today.year(), today.month())

    def _select_today(self):
        today = QDate.currentDate()
        calendar = self.calendarWidget()
        calendar.setCurrentPage(today.year(), today.month())
        calendar.setSelectedDate(today)
        self.setDate(today)
        popup = calendar.parentWidget()
        if popup is not None:
            popup.hide()


def make_card():
    """白色卡片容器 + 柔和投影（Qt QSS 无 box-shadow，用图形效果实现层次）。"""
    frame = QFrame()
    frame.setObjectName("card")
    effect = QGraphicsDropShadowEffect(frame)
    effect.setBlurRadius(24)
    effect.setOffset(0, 5)
    effect.setColor(QColor(22, 40, 63, 42))
    frame.setGraphicsEffect(effect)
    return frame


# 保存结果三态：成功 / 失败 / 用户主动取消。
# 取消和失败必须分开——失败要提示处理，取消只是这次不存；混成一个 False
# 会让"关闭窗口"误把用户的选择当成故障，反复弹"保存失败"且关不掉。
SAVE_OK = "ok"
SAVE_FAIL = "fail"
SAVE_CANCEL = "cancel"


def make_scroll_page(page):
    """把页面包进纵向滚动容器：矮屏（1366×768、1080p@125%）可滚动，高屏不出现滚动条。

    横向用 AsNeeded：内容真的排不下时（窄屏、高缩放到 125%/150%）给出横向滚动条，
    否则右侧控件会被直接裁掉、用户既看不见也点不到。
    """
    scroll = QScrollArea()
    scroll.setObjectName("pageScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setWidget(page)
    return scroll


def primary_button(text):
    button = QPushButton(text)
    button.setObjectName("primaryButton")
    button.setMinimumHeight(38)
    return button


def info(parent, title, text):
    """统一的信息弹窗入口。

    和 accounts._warn 同样的理由：PySide6 的 QMessageBox.information 是 C++ 静态
    方法，没法 mock 替换，不收敛成模块级函数，"点保存 → 弹成功提示 → 清空页面"
    这条最重要的流程就只能靠人手点。
    """
    QMessageBox.information(parent, title, text)


def fullscreen_button(callback):
    """表格右上角的「全屏查看」按钮：统一外观与位置，点击交给调用方处理。"""
    button = QPushButton("全屏查看")
    button.setObjectName("fullscreenButton")
    button.setCursor(Qt.PointingHandCursor)
    button.setToolTip("在独立窗口中完整查看该表格，关闭后回到本页")
    button.clicked.connect(lambda _checked=False: callback())
    return button


# Qt 的 QWIDGETSIZE_MAX：相当于「高度不限」
MAX_WIDGET_HEIGHT = 16777215
MAX_WIDGET_WIDTH = 16777215


class NavStack(QWidget):
    """左侧纵向栏目菜单 + 右侧页面容器。

    对外提供与 QTabWidget 同名的最小接口（addTab / count / widget /
    currentIndex / currentWidget / setCurrentIndex），因此页面内部跳转与
    既有测试不需要区分「页签」与「侧边菜单」。栏目顺序就是 addTab 的顺序，
    第一个栏目是默认入口。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        self.menu = make_card()
        # 侧栏换成深藏蓝：改名后 QFrame#card 不再命中它，由 QSS 的 QFrame#navCard 接管。
        # 宽度仍是 198，几何断言不受影响。
        self.menu.setObjectName("navCard")
        self.menu.setFixedWidth(198)
        self._menu_layout = QVBoxLayout(self.menu)
        self._menu_layout.setContentsMargins(12, 14, 12, 14)
        self._menu_layout.setSpacing(6)
        self._menu_layout.addStretch(1)
        self._buttons = []

        self._stack = QStackedWidget()
        layout.addWidget(self.menu, 0)
        layout.addWidget(self._stack, 1)

    def addTab(self, page, title):
        index = self._stack.addWidget(page)
        button = QPushButton(title)
        button.setObjectName("navButton")
        button.setCheckable(True)
        button.setCursor(Qt.PointingHandCursor)
        button.setMinimumHeight(44)
        button.clicked.connect(lambda _checked=False, i=index: self.setCurrentIndex(i))
        # 先把按钮插在末尾的弹簧之前，避免整列菜单被顶到中间
        self._menu_layout.insertWidget(self._menu_layout.count() - 1, button)
        self._buttons.append(button)
        if index == 0:
            self.setCurrentIndex(0)
        return index

    def count(self):
        return self._stack.count()

    def widget(self, index):
        return self._stack.widget(index)

    def currentIndex(self):
        return self._stack.currentIndex()

    def currentWidget(self):
        return self._stack.currentWidget()

    def setCurrentIndex(self, index):
        if index < 0 or index >= self._stack.count():
            return
        self._stack.setCurrentIndex(index)
        for i, button in enumerate(self._buttons):
            button.setChecked(i == index)


class FullScreenTableDialog(QDialog):
    """二级全屏窗口：把指定表格临时搬进与主窗口等大的窗口里展示。

    不复制数据，而是把同一个 QTableWidget 移进弹窗、关闭时移回原布局，
    所以滚动位置、选中行、单元格里的编辑控件、行颜色都原样保留，
    原页面的查询条件与其他交互也不受影响。
    """

    def __init__(self, table, title, parent=None):
        super().__init__(parent)
        self._table_ref = table
        self._restored = False
        self.setObjectName("fullscreenDialog")
        self.setWindowTitle(f"{title} · 全屏查看")
        self.setSizeGripEnabled(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        head = QHBoxLayout()
        heading = QLabel(title)
        heading.setObjectName("sectionTitle")
        head.addWidget(heading)
        head.addStretch()
        hint = QLabel("按 Esc 或「返回」关闭")
        hint.setObjectName("subtitle")
        head.addWidget(hint)
        back_button = QPushButton("返回")
        back_button.clicked.connect(self.reject)
        head.addWidget(back_button)
        layout.addLayout(head)
        self._body = layout

        # 记住表格在原布局中的位置、拉伸系数与对齐方式，关闭时按原样放回去。
        # 注意：表格往往放在**嵌套子布局**里（例如价格页的台账类型表在左栏的
        # QVBoxLayout 中），只查顶层布局的 indexOf 会得到 -1，恢复时就会把它插到
        # 卡片布局的最前面，导致全屏返回后排版完全乱掉。所以要递归找真正的归属布局。
        self._origin_parent = table.parentWidget()
        top_layout = self._origin_parent.layout() if self._origin_parent else None
        self._origin_layout, self._origin_index = self._find_owning_layout(top_layout, table)
        self._origin_stretch = 0
        self._origin_alignment = Qt.Alignment()
        if self._origin_layout is not None and self._origin_index >= 0:
            # 只有盒式布局才有 stretch(index)，其他布局按 0 处理
            self._origin_stretch = (
                self._origin_layout.stretch(self._origin_index)
                if isinstance(self._origin_layout, QBoxLayout) else 0
            )
            item = self._origin_layout.itemAt(self._origin_index)
            if item is not None:
                self._origin_alignment = item.alignment()
            self._origin_layout.removeWidget(table)
        self._origin_max_height = table.maximumHeight()
        self._origin_min_height = table.minimumHeight()
        self._origin_max_width = table.maximumWidth()
        table.setMaximumHeight(MAX_WIDGET_HEIGHT)
        table.setMinimumHeight(0)
        # 有限宽的表（如台账类型表限 720）在全屏里必须放开，否则"全屏"还是窄条
        table.setMaximumWidth(MAX_WIDGET_WIDTH)
        layout.addWidget(table, 1)
        self._fit_to_parent()

    def _fit_to_parent(self):
        window = self.parentWidget().window() if self.parentWidget() else None
        if window is None:
            return
        self.resize(max(880, window.width()), max(560, window.height()))
        center = window.frameGeometry().center()
        self.move(center.x() - self.width() // 2, center.y() - self.height() // 2)

    @staticmethod
    def _find_owning_layout(layout, widget, _guard=0):
        """递归找出真正直接包含 widget 的布局及其索引，找不到返回 (None, -1)。

        Args:
            layout: 起始布局（通常是控件父级的顶层布局）。
            widget: 要找的表格控件。
            _guard: 递归深度保护，避免异常结构下无限递归。

        Returns:
            (QLayout | None, int): 所属布局与该控件在布局中的索引。
        """
        if layout is None or _guard > 16:
            return None, -1
        for index in range(layout.count()):
            item = layout.itemAt(index)
            if item is None:
                continue
            if item.widget() is widget:
                return layout, index
            child_layout = item.layout()
            if child_layout is not None:
                found_layout, found_index = FullScreenTableDialog._find_owning_layout(
                    child_layout, widget, _guard + 1)
                if found_layout is not None:
                    return found_layout, found_index
        return None, -1

    def restore_table(self):
        """把表格放回原布局（幂等，accept / reject / 关闭 都会走到）。"""
        if self._restored:
            return
        self._restored = True
        table = self._table_ref
        table.setMaximumHeight(self._origin_max_height)
        table.setMinimumHeight(self._origin_min_height)
        table.setMaximumWidth(self._origin_max_width)
        if self._origin_parent is None:
            return
        # 先把表格从弹窗摘出来并交还原父控件——即使找不到原布局，表格也不能
        # 留在即将销毁的弹窗里跟着消失。
        self._body.removeWidget(table)
        table.setParent(self._origin_parent)
        if self._origin_layout is None or self._origin_index < 0:
            table.show()
            return
        self._origin_layout.insertWidget(self._origin_index, table, self._origin_stretch)
        if self._origin_alignment:
            self._origin_layout.setAlignment(table, self._origin_alignment)
        table.show()

    def done(self, result):
        self.restore_table()
        super().done(result)

    def closeEvent(self, event):
        self.restore_table()
        super().closeEvent(event)


class UnitListModel(QAbstractListModel):
    """单位候选模型：显示用名称，匹配用「名称 + 拼音首字母」。

    QCompleter 按 completionRole 指定的角色做过滤，按 DisplayRole 显示。
    把两者分开，就能让「来水」和「zlsgs」共用同一套 contains 匹配，
    不必自己接管弹窗逻辑。
    """

    def __init__(self, names=(), parent=None):
        super().__init__(parent)
        self._names = []
        self._searches = []
        self._lookup = {}
        self.setUnits(names)

    def rowCount(self, parent=None):
        return len(self._names)

    def data(self, index, role=Qt.DisplayRole):
        row = index.row()
        if not index.isValid() or row >= len(self._names):
            return None
        if role == Qt.DisplayRole:
            return self._names[row]
        if role == Qt.EditRole:
            return self._searches[row]
        return None

    def setUnits(self, names):
        self.beginResetModel()
        self._names = [str(name) for name in names]
        self._searches = [search_text(name) for name in self._names]
        # 两个列表由同一个 names 派生，长度必然一致；strict 让将来改动出错时立刻暴露
        self._lookup = dict(zip(self._searches, self._names, strict=True))
        self.endResetModel()

    def nameForSearch(self, search):
        """检索串 → 单位名。选中候选后用它还原成纯名称。

        名称本身可能带空格（如"10.27  保安公司"），不能靠切空格还原，
        只能查表。
        """
        return self._lookup.get(search, search)


class DuplicateCustomerDialog(QDialog):
    """同一天 + 同单位 + 同姓名命中已有台账时的选择弹窗。

    返回 "append" / "new" / "cancel"，append 时 target_id 为被补录的记录 id。
    """

    def __init__(self, matches, parent=None):
        super().__init__(parent)
        self.target_id = matches[0]["id"]
        self.choice = "cancel"
        first = matches[0]
        self.setWindowTitle("同日同客户台账提示")
        # 七列（含「项目摘要」）挤在默认宽度里会被截掉，给个够用的初始尺寸
        self.resize(900, 420)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        unit = first["unit"] or "（未填单位）"
        # 文案必须写清是哪一天：以前写"今天"，补录历史日期时用户会以为
        # 系统拿当天的数据来比对，误判成"不同天也弹窗"。
        layout.addWidget(QLabel(
            f"{first['record_date']} 当天，「{unit} / {first['name']}」"
            f"已存在 {len(matches)} 条台账记录："))
        table = QTableWidget(len(matches), 7)
        table.setHorizontalHeaderLabels(
            ("台账", "日期", "类型", "记账人", "项目数", "金额", "项目摘要"))
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        for row, match in enumerate(matches):
            owner = match["created_by"] or "—"
            if match["updated_by"] and match["updated_by"] != owner:
                owner = f'{owner}（{match["updated_by"]} 追加过）'
            values = (
                f'#{match["id"]}', match["record_date"], match["channel"], owner,
                str(match["item_count"]), money(match["total_cents"]), match["item_summary"],
            )
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.UserRole, match["id"])
                if col != 6:
                    item.setTextAlignment(Qt.AlignCenter)
                table.setItem(row, col, item)
        table.selectRow(0)
        table.itemSelectionChanged.connect(
            lambda: setattr(self, "target_id", table.item(table.currentRow(), 0).data(Qt.UserRole)))
        layout.addWidget(table)
        tip = QLabel(
            "说明：仅当「同一天 + 同单位 + 同姓名」时出现本提示。\n"
            "若为同一人的同一笔业务、仅需追加项目，请选择「补录至选中记录」；\n"
            "若为同名不同人，或属两笔独立结算的业务，请选择「另开新台账」。")
        tip.setStyleSheet(f"color:{TEXT_DISABLED};")
        tip.setWordWrap(True)
        layout.addWidget(tip)

        buttons = QDialogButtonBox(self)
        append_button = buttons.addButton("补录至选中记录", QDialogButtonBox.AcceptRole)
        new_button = buttons.addButton("另开新台账", QDialogButtonBox.ActionRole)
        cancel_button = buttons.addButton("取消", QDialogButtonBox.RejectRole)
        append_button.setObjectName("primaryButton")
        append_button.clicked.connect(lambda: self._finish("append"))
        new_button.clicked.connect(lambda: self._finish("new"))
        cancel_button.clicked.connect(lambda: self._finish("cancel"))
        layout.addWidget(buttons)

    def _finish(self, choice):
        self.choice = choice
        self.accept() if choice != "cancel" else self.reject()


class PendingRecordsDialog(QDialog):
    """待查记录核对。

    这些钱已经计入汇总（所以月度金额对得上），但导入时被判定金额可疑，
    必须由人逐笔确认。确认后关闭关联问题、记录转回 ok——这是 pending 状态
    唯一的出口，否则"账目自检"会一直提示有 N 笔待查。
    """

    HEADERS = ("日期", "台账类型", "单位", "姓名", "金额（元）", "待查原因", "批次")

    def __init__(self, db, current_user, start="", end="", channel="", parent=None):
        super().__init__(parent)
        self.db = db
        self.current_user = current_user or {}
        self.start, self.end, self.channel = start, end, channel
        self.setWindowTitle("待查记录核对")
        self.resize(1100, 640)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        self.summary = QLabel()
        self.summary.setObjectName("summaryLabel")
        layout.addWidget(self.summary)

        self.table = QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(self.HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.Stretch)
        layout.addWidget(self.table, 1)

        tip = QLabel("标记已核对 = 确认这些金额属实（冲销、特殊折让等），记录转为正常；"
                     "若金额确实有错，请先在“记录查询”里改正，再回来确认。")
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color:{TEXT_DISABLED};")
        layout.addWidget(tip)

        buttons = QDialogButtonBox(self)
        self.select_all_button = buttons.addButton("全选", QDialogButtonBox.ActionRole)
        self.confirm_button = buttons.addButton("标记已核对", QDialogButtonBox.AcceptRole)
        close_button = buttons.addButton("关闭", QDialogButtonBox.RejectRole)
        self.confirm_button.setObjectName("primaryButton")
        self.select_all_button.clicked.connect(self.table.selectAll)
        self.confirm_button.clicked.connect(self.confirm_selected)
        close_button.clicked.connect(self.reject)
        layout.addWidget(buttons)

        self.load()

    def load(self):
        rows = self.db.get_pending_records(self.start, self.end, self.channel)
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = (
                row["record_date"], row["channel"], row["unit"] or "—", row["name"],
                money(row["total_cents"]),
                row["issue_titles"] or "（历史待查，无问题明细）",
                f'#{row["import_batch_id"]}' if row["import_batch_id"] else "—",
            )
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.UserRole, row["id"])
                if col != 5:
                    item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(index, col, item)
        total = sum(r["total_cents"] for r in rows)
        self.summary.setText(
            f"共 {len(rows)} 笔待查，合计 {money(total)}"
            + (f"　区间 {self.start} ~ {self.end}" if self.start else ""))
        self.confirm_button.setEnabled(bool(rows))
        return rows

    def confirm_selected(self):
        rows = sorted({self.table.item(index.row(), 0).data(Qt.UserRole)
                       for index in self.table.selectionModel().selectedRows()})
        if not rows:
            QMessageBox.information(
                self, "未选择记录",
                "请先选中需要核对的记录，可按住 Ctrl 键多选。")
            return
        answer = QMessageBox.question(
            self, "核对确认",
            f"即将把选中的 {len(rows)} 笔台账标记为「已核对」。\n\n"
            "请确认这些记录的实收与折后金额均已核实无误。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.db.confirm_records_checked(
            rows, operator=(self.current_user.get("name") or ""))
        self.load()


class PackageDialog(QDialog):
    """新建 / 编辑套餐模板。

    一行一个项目，同一个项目允许出现多行：彩超按部位、化验按组套的价格常常
    不一样，所以单价和折后金额可以逐行填写。折后是给科室的诊断费/返款，
    每个人的折扣比例不同，套餐里留空就等套用时再按人填。
    """

    def __init__(self, database, parent=None, package=None):
        super().__init__(parent)
        self.db = database
        self.package = package
        self.rows = []
        self.item_map = {item["code"]: item for item in database.get_items()}
        self.result = None
        self.setWindowTitle("新建套餐" if package is None else f'编辑套餐：{package["name"]}')
        self.setMinimumSize(780, 540)
        self.resize(820, 580)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        form = QFormLayout()
        self.name_edit = QLineEdit(package["name"] if package else "")
        self.name_edit.setPlaceholderText("例如：健康证、入职体检、XX 公司年度体检")
        self.note_edit = QLineEdit(package["note"] if package else "")
        self.note_edit.setPlaceholderText("可选，例如：固定胸片 + 普检 + 化验")
        # 备注一分为二：另一个格填这个套餐的打包实收金额（病人实际交的钱）。
        # 它与明细单价合计可以不等，导出时直接写进「金额」列。
        self.charge_edit = QLineEdit()
        self.charge_edit.setPlaceholderText("可选，这个套餐一共收多少钱，例如 80")
        self.charge_edit.setValidator(QDoubleValidator(0.0, 9999999.99, 2, self))
        if package and package.get("charge_cents") is not None:
            self.charge_edit.setText(f'{package["charge_cents"] / 100:.2f}')
        form.addRow("套餐名称", self.name_edit)
        form.addRow("备注", self.note_edit)
        form.addRow("实收金额（元）", self.charge_edit)
        layout.addLayout(form)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("项目", "数量", "单价（元）", "折后金额（元）", "操作"))
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for col, width in ((1, 120), (2, 140), (3, 150), (4, 90)):
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.Fixed)
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)

        hint = QLabel(
            "单价已按当前默认价填好，可以直接改成这个套餐的价——"
            "只对当前套餐生效，不会改动「体检项目与默认价格」，默认价调整也不会反过来改这里。"
            "清空则改为跟随默认价；同一个项目可以加多行（例如彩超按部位分别定价）。"
            "「折后金额」是给检查科室的诊断费/返款，每个人的折扣比例不同，"
            "套餐里留空就等套用时再按人填。「实收金额」是这个套餐打包收的钱"
            "（如健康证 80 元），登记套用后它就是这一单的真实金额，导出时写进「金额」列。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #46586E;")
        layout.addWidget(hint)

        tools = QHBoxLayout()
        add_row_button = QPushButton("添加一行")
        add_row_button.clicked.connect(lambda: self._add_row(focus=True))
        tools.addWidget(add_row_button)
        # 项目几十个，光靠下拉翻很费劲（登记页早有这个搜索框，这里之前漏了）。
        # 输入关键字只影响下拉里能翻到的选项，不动任何一行已经选好的项目。
        self.item_search = QLineEdit()
        self.item_search.setPlaceholderText("搜索项目名称…")
        self.item_search.setClearButtonEnabled(True)
        self.item_search.setFixedWidth(190)
        self.item_search.setToolTip("输入关键字后，各行「项目」下拉只保留名称匹配的选项")
        self.item_search.textChanged.connect(self._filter_item_choices)
        # 在搜索框里按回车只应"过滤"，不该提交对话框（保存套餐是默认按钮，
        # 不拦的话手一快回车就把套餐存了/把窗口关了）
        self.item_search.installEventFilter(self)
        tools.addWidget(self.item_search)
        tools.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存套餐")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        tools.addWidget(buttons)
        layout.addLayout(tools)

        for line in (package["items"] if package else []):
            self._add_row(code=line["code"], quantity=line["quantity"],
                          price=line["unit_price_cents"],
                          final=line.get("final_amount_cents"))
        if not self.rows:
            self._add_row()
        self.name_edit.setFocus()

    def _add_row(self, code=None, quantity=1, price=None, final=None, focus=False):
        combo = QComboBox()
        # 下拉别一次铺满屏幕：上百个项目时，可见行数限制 + 上面的搜索框配合用
        combo.setMaxVisibleItems(12)
        combo.setToolTip("可直接键入项目名称筛选（若下拉太长，用上方「搜索项目名称」）")
        enabled_codes = set()
        keyword = self._item_keyword()
        for item in self.item_map.values():
            if not item["enabled"]:
                continue
            enabled_codes.add(item["code"])
            if keyword and keyword not in item["name"].lower() and item["code"] != code:
                continue
            combo.addItem(item["name"], item["code"])
        # 编辑旧套餐时项目可能已被停用：临时放回下拉，避免整行被悄悄丢掉
        stale = self.item_map.get(code) if code else None
        if stale is not None and code not in enabled_codes:
            combo.addItem(f'{stale["name"]}（已停用）', code)
        index = combo.findData(code) if code else 0
        combo.setCurrentIndex(max(0, index))

        quantity_spin = QSpinBox()
        quantity_spin.setRange(1, 999)
        quantity_spin.setValue(int(quantity or 1))
        quantity_spin.setSuffix(" 份")
        quantity_spin.setAlignment(Qt.AlignCenter)

        price_edit = QLineEdit()
        price_edit.setPlaceholderText("默认")
        price_edit.setAlignment(Qt.AlignCenter)
        price_edit.setValidator(QDoubleValidator(0.0, 9999999.99, 2, self))
        if price is not None:
            price_edit.setText(f"{price / 100:.2f}")

        final_edit = QLineEdit()
        final_edit.setPlaceholderText("套用时填")
        final_edit.setAlignment(Qt.AlignCenter)
        final_edit.setValidator(QDoubleValidator(0.0, 9999999.99, 2, self))
        if final is not None:
            final_edit.setText(f"{final / 100:.2f}")

        row = {"combo": combo, "quantity": quantity_spin,
               "price": price_edit, "final": final_edit}
        remove_button = QPushButton("移除")
        remove_button.setObjectName("dangerButton")
        remove_button.clicked.connect(lambda _checked=False, r=row: self._remove_row(r))

        index = self.table.rowCount()
        self.table.insertRow(index)
        self.table.setCellWidget(index, 0, combo)
        self.table.setCellWidget(index, 1, quantity_spin)
        self.table.setCellWidget(index, 2, price_edit)
        self.table.setCellWidget(index, 3, final_edit)
        self.table.setCellWidget(index, 4, remove_button)
        self.rows.append(row)
        combo.currentIndexChanged.connect(lambda _i, r=row: self._refresh_placeholders(r))
        self._refresh_placeholders(row)
        if focus:
            combo.setFocus()

    def eventFilter(self, obj, event):
        """搜索框里回车只做过滤，不触发对话框的默认按钮（保存套餐）。"""
        if (obj is getattr(self, "item_search", None)
                and event.type() == QEvent.KeyPress
                and event.key() in (Qt.Key_Return, Qt.Key_Enter)):
            self._filter_item_choices()
            return True
        return super().eventFilter(obj, event)

    def _item_keyword(self):
        """当前搜索关键字（小写）。没有搜索框时返回空串，便于单独构造使用。"""
        box = getattr(self, "item_search", None)
        return box.text().strip().lower() if box else ""

    def _filter_item_choices(self, *_args):
        """按搜索关键字重建各行「项目」下拉，但**保留每行已选中的项目**。

        保留当前项是这条逻辑的关键：重建下拉如果不把已选项加回去，行里会
        悄悄跳到第一个项目，保存时就把用户选的项目改掉了——搜索只是找得更快，
        绝不能改已经填好的内容。
        """
        keyword = self._item_keyword()
        for row in self.rows:
            combo = row["combo"]
            current = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            for item in self.item_map.values():
                # 停用项目只在它正是这一行已选中的时候显示（编辑旧套餐要能回显）
                if not item["enabled"] and item["code"] != current:
                    continue
                # 被关键字过滤掉的选项不显示，但当前选中项始终保留
                if keyword and keyword not in item["name"].lower() and item["code"] != current:
                    continue
                display = item["name"] if item["enabled"] else f'{item["name"]}（已停用）'
                combo.addItem(display, item["code"])
            # current 是 None 表示这一行压根没选过项目（例如零命中时新加的行）。
            # 这时必须保持"空"，不能兜底到 0——否则清空搜索后它会被自动选中
            # 第一个项目（普检）、价格填 0.00，保存时就多出一条没人要的明细。
            index = combo.findData(current) if current is not None else -1
            combo.setCurrentIndex(index)
            combo.blockSignals(False)
            self._refresh_placeholders(row)

    def _remove_row(self, row):
        if row not in self.rows:
            return
        index = self.rows.index(row)
        self.rows.pop(index)
        self.table.removeRow(index)

    def _refresh_placeholders(self, row):
        item = self.item_map.get(row["combo"].currentData())
        if not item:
            return
        price_default = f'{item["price_cents"] / 100:.2f}'
        row["price"].setPlaceholderText(f'默认 {price_default}')
        # 选好项目就把默认单价直接填进框里，而不是只放在占位符里。
        # 用户要的是"新建套餐时能直接改价"，空着等于每次都得多敲一遍。
        # 只在"还空着"或"当前值仍是上次自动填的价"时才覆盖：用户改过的一律不动。
        # 编辑已有套餐不预填——那会把当初"跟随默认价"的行悄悄改成固定价。
        # 折后金额没有默认值：它按每个人的折扣比例而定，必须人手填。
        if self.package is not None:
            return
        edit = row["price"]
        current = edit.text().strip()
        if not current or current == row.get("auto_price"):
            edit.setText(price_default)
            row["auto_price"] = price_default

    @staticmethod
    def _parse_money(edit):
        text = edit.text().strip()
        return None if not text else cents(text)

    def _collect(self):
        items = []
        for row in self.rows:
            code = row["combo"].currentData()
            if not code:
                continue
            items.append({
                "code": code,
                "quantity": row["quantity"].value(),
                "unit_price_cents": self._parse_money(row["price"]),
                "final_amount_cents": self._parse_money(row["final"]),
            })
        return items

    def _on_accept(self):
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(
                self, "套餐名称为空", "请填写套餐名称后再保存。")
            return
        items = self._collect()
        if not items:
            QMessageBox.warning(
                self, "套餐内容为空", "套餐至少需包含一个体检项目，请先添加项目。")
            return
        self.result = {
            "name": name,
            "note": self.note_edit.text().strip(),
            "charge_cents": self._parse_money(self.charge_edit),
            "items": items,
        }
        self.accept()


class AuditByOperatorDialog(QDialog):
    """账目自检：按记账人核对某个时间段里的账，只统计实收金额。

    原来自检弹的是一串口径结论（账面合计 / 明细合计 / 返款合计 …），前台看不懂，
    也不关心"给科室的返款"这条线。现在直接回答两个问题：
    这个人在这段时间记了哪些账、一共收了多少钱。
    """

    COLUMNS = ("序号", "日期", "台账类型", "单位 / 套餐", "姓名", "实收（元）", "折后（元）")

    def __init__(self, database, start_date, end_date, channel, parent=None):
        super().__init__(parent)
        self.db = database
        self.records = database.list_records(
            start_date=start_date, end_date=end_date, channel=channel)
        self.setWindowTitle("账目自检 · 按记账人核对")
        self.setMinimumSize(1000, 620)
        self.resize(1060, 680)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        title = QLabel("账目自检")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)

        range_text = (f"区间：{start_date} ~ {end_date}    台账类型：{channel or '全部'}"
                      f"    共 {len(self.records)} 笔")
        hint = QLabel(range_text)
        hint.setObjectName("subtitle")
        layout.addWidget(hint)

        pick_row = QHBoxLayout()
        pick_row.setSpacing(8)
        pick_row.addWidget(QLabel("记账人"))
        self.operator_combo = QComboBox()
        self.operator_combo.setFixedWidth(180)
        self.operator_combo.currentIndexChanged.connect(self._reload)
        pick_row.addWidget(self.operator_combo)
        note = QLabel("选一个记账人，核对他在这个区间里记的全部账目；金额只统计实收。")
        note.setObjectName("subtitle")
        pick_row.addWidget(note)
        pick_row.addStretch()
        layout.addLayout(pick_row)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        for col in (0, 1, 2, 4, 5, 6):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setStretchLastSection(False)
        layout.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.summary = QLabel("共 0 笔  ·  实收合计 ¥0.00")
        self.summary.setObjectName("summaryLabel")
        footer.addWidget(self.summary)
        footer.addStretch()
        close_button = QPushButton("关闭")
        close_button.setObjectName("primaryButton")
        close_button.clicked.connect(self.accept)
        footer.addWidget(close_button)
        layout.addLayout(footer)

        self._fill_operators()
        self._reload()

    def _fill_operators(self):
        names = sorted({(r["created_by"] or "").strip() for r in self.records})
        self.operator_combo.blockSignals(True)
        self.operator_combo.addItem("全部记账人", None)
        for name in names:
            self.operator_combo.addItem(name or "（未署名）", name)
        self.operator_combo.blockSignals(False)

    @staticmethod
    def _real_cents(record):
        """这条账的实收：套餐打包价 + 套餐之外手工加的项目（SQL 里已算好）。"""
        return int(record["real_cents"] or 0)

    def _reload(self, *_args):
        who = self.operator_combo.currentData()
        if who is None:
            rows = list(self.records)
        else:
            rows = [r for r in self.records if (r["created_by"] or "").strip() == who]

        self.table.setRowCount(len(rows))
        total = 0
        for index, record in enumerate(rows):
            real_cents = self._real_cents(record)
            total += real_cents
            unit_text = (record["unit"] or "").strip()
            package_text = (record["package_name"] or "").strip()
            if unit_text and package_text:
                place = f"{unit_text} · {package_text}"
            else:
                place = unit_text or package_text or "—"
            values = (
                str(index + 1), record["record_date"], record["channel"], place,
                record["name"], money(real_cents), money(record["total_cents"]),
            )
            for col, value in enumerate(values):
                cell = money_item(value) if col in (5, 6) else QTableWidgetItem(value)
                if col in (0, 1, 2, 4):
                    cell.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(index, col, cell)
        self.summary.setText(f"共 {len(rows)} 笔  ·  实收合计 {money(total)}")


class MainWindow(QMainWindow):
    def __init__(self, database=None, current_user=None):
        super().__init__()
        self.db = database or Database()
        self.current_user = current_user  # {"id", "name", "is_admin"}，测试可为 None
        # 一单的全部状态收在 EntryDraft 里：明细行的增删改、待删 id、保存后的行 id
        # 回填都走它，界面层不再直接动列表（见 ledger/entry_draft.py 的说明）。
        # 下面几个 @property 只是名字兼容，真实值都在 self.draft 里，不存在两份状态。
        self.draft = EntryDraft()
        self.original_channel = None
        self.entry_dirty = False
        self.syncing_line = False
        self.entry_locked = False  # True=当前记录由他人录入，已有内容不可改
        self.entry_can_append = False  # 他人记录：可追加新项目行（方案 B）
        self.entry_record_owner = ""
        self.dup_declined_key = None  # 用户选择"取消"的查重键，避免反复弹窗
        self.entry_last_error = ""    # 最近一次保存失败的原因，关窗提示要用
        self.price_syncing = False
        self.price_widgets = {}
        self.autosave_timer = QTimer(self)
        self.autosave_timer.setSingleShot(True)
        self.autosave_timer.setInterval(500)
        self.autosave_timer.timeout.connect(self._autosave_timeout)

        # 标题带上版本号：现场报问题时报一句"标题栏写着 v1.9.5"就能对上号，
        # 不用再翻文件属性（exe 属性里的版本号也一起打了，见 packaging/version_info.txt）。
        self.setWindowTitle(f"{APP_NAME}  v{APP_VERSION}")
        self.resize(1420, 900)
        # 适配 1366×768 / 1080p@125%：最小尺寸放宽，配合各页最小高度下调，避免底部被顶出屏幕。
        # 左侧栏目菜单占 212px（198 宽 + 14 间距），最小宽度相应加回来，
        # 否则「记录查询」的筛选条件行在最小窗口下会被挤出可视区。
        self.setMinimumSize(1240, 680)

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)
        root.addLayout(self._build_header())

        self.nav = NavStack()
        self.nav.addTab(self._build_entry_tab(), "台账登记")
        self.nav.addTab(self._build_query_tab(), "记录查询")
        self.nav.addTab(self._build_stats_tab(), "统计")
        self.nav.addTab(self._build_price_tab(), "价格与项目设置")
        self.nav.addTab(self._build_package_tab(), "套餐模板")
        self.nav.addTab(self._build_data_tab(), "数据管理")
        root.addWidget(self.nav, 1)
        self.setCentralWidget(central)

        self._default_status = f"数据保存位置：{self.db.path}"
        self.statusBar().showMessage(self._default_status)
        self._load_channel_settings()
        self._load_package_settings()
        self._reload_channel_combos()
        self._load_price_settings()
        self._refresh_entry_item_prices()
        self._refresh_entry_packages()
        self.refresh_records()
        self.new_record()
        self._setup_unit_completer()

    def _build_header(self):
        layout = QHBoxLayout()
        layout.setSpacing(14)
        # 医院 logo + 标题文字，水平居中对齐
        logo_path = asset_path("icon.png")
        if logo_path.exists():
            logo_label = QLabel()
            pixmap = QPixmap(str(logo_path))
            if not pixmap.isNull():
                logo_label.setPixmap(pixmap.scaled(44, 44, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                logo_label.setFixedSize(48, 48)
                logo_label.setAlignment(Qt.AlignCenter)
                layout.addWidget(logo_label)
        title_box = QVBoxLayout()
        title = QLabel("健康管理中心  台账系统")
        title.setObjectName("appTitle")
        subtitle = QLabel("登记 · 查询 · 改价 · Excel 导出")
        subtitle.setObjectName("subtitle")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        layout.addLayout(title_box)
        layout.addStretch()
        if self.current_user:
            role = "管理员" if self.current_user.get("is_admin") else "记账员"
            self.user_badge = QLabel(f'当前用户：{self.current_user["name"]}（{role}）')
            self.user_badge.setObjectName("badge")
            layout.addWidget(self.user_badge)
            account_button = QPushButton("账户管理")
            account_button.clicked.connect(self.open_account_manager)
            layout.addWidget(account_button)
            switch_button = QPushButton("切换账户")
            switch_button.clicked.connect(self.switch_account)
            layout.addWidget(switch_button)
        badge = QLabel("本地单机版  ·  数据自动保存")
        badge.setObjectName("badge")
        layout.addWidget(badge)
        return layout

    def _operator_name(self):
        return self.current_user["name"] if self.current_user else ""

    def open_account_manager(self):
        if not self.current_user:
            return
        AccountManagerDialog(self.db, self.current_user, self).exec()

    def switch_account(self):
        if self.db.user_count() == 0:
            return
        # 切换前强制保存当前未落盘内容
        if self.entry_dirty and self._entry_valid():
            self._save_record_now()
        dialog = LoginDialog(self.db, self)
        if dialog.exec() == QDialog.Accepted and dialog.user:
            self.current_user = dialog.user
            role = "管理员" if self.current_user.get("is_admin") else "记账员"
            self.user_badge.setText(f'当前用户：{self.current_user["name"]}（{role}）')
            self.statusBar().showMessage(f'已切换为 {self.current_user["name"]}。', 5000)
            # 切换用户后，当前打开的记录可能变为只读（或恢复可编辑）
            if self.current_record_id:
                allowed, reason = self._entry_permission(self.current_record_id)
                self._set_entry_locked(not allowed, reason, can_append=bool(self.current_user))
                if allowed:
                    self.entry_title.setText(f"修改台账  #{self.current_record_id}")
                    self.autosave_label.setText("自动保存：修改后自动保存")
                else:
                    self.entry_title.setText(
                        f"补录台账  #{self.current_record_id}（原记账人 {self.entry_record_owner or '他人'}）")
            self.refresh_records()

    def _build_entry_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        basic = make_card()
        # 两行各自一条横向布局：原来用网格，两行共享列宽，加了「检索套餐」之后
        # 姓名框被迫跟着变宽。分行以后套餐行吃满宽度，姓名框收窄到自己该有的宽度。
        basic_layout = QVBoxLayout(basic)
        basic_layout.setContentsMargins(16, 13, 16, 13)
        basic_layout.setSpacing(8)
        self.entry_title = QLabel("新增台账")
        self.entry_title.setObjectName("sectionTitle")
        basic_layout.addWidget(self.entry_title)
        self.date_edit = TodayJumpDateEdit(QDate.currentDate())
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        # 日期 / 台账类型 / 姓名三个框统一 150，第一行三组等距排开，右端与第二行对齐
        self.date_edit.setFixedWidth(150)
        self.channel_combo = QComboBox()
        self.channel_combo.addItems(CHANNELS)
        self.channel_combo.setFixedWidth(150)
        self.unit_edit = QLineEdit()
        self.unit_edit.setPlaceholderText("请输入单位名称")
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("请输入姓名")
        # 姓名两三个字就够，固定 150 把宽度让给上面的套餐行
        self.name_edit.setFixedWidth(150)
        # 套餐模板跟着单位一起上移：前台的录入顺序是「先选套餐带出项目 → 填姓名 →
        # 点保存」，把套餐留在下方明细区等于每次都要往回找。
        self.package_combo = QComboBox()
        # 260 = 原 340 让出「取消套餐」按钮的 72 + 间距 8，两行右端仍然齐平；
        # 改这三处宽度时要一起调
        self.package_combo.setFixedWidth(260)
        self.package_combo.addItem("选择套餐模板…", None)
        self.package_combo.setItemData(0, "", Qt.UserRole + 1)   # 占位项不参与检索
        self.package_combo.currentIndexChanged.connect(self._sync_apply_package_button)
        self.apply_package_button = QPushButton("套用")
        self.apply_package_button.setEnabled(False)
        self.apply_package_button.setToolTip("把选中套餐里的项目按当前价格表加入明细")
        self.apply_package_button.clicked.connect(self.apply_package)
        # 取消套餐价：只在有打包价时出现，平时不占版面
        self.cancel_package_button = QPushButton("取消套餐")
        self.cancel_package_button.setFixedWidth(72)
        self.cancel_package_button.setToolTip(
            "取消这一单的套餐打包价，改按明细单价结算（明细项目都保留）")
        self.cancel_package_button.clicked.connect(self._cancel_package)
        self.cancel_package_button.setVisible(False)
        # 套餐检索框：和「检索项目」一样，输入即筛下拉列表。
        # 名字带 entry_ 前缀，避免和套餐模板页那个过滤表格的 package_search 撞车。
        self.entry_package_search = QLineEdit()
        self.entry_package_search.setPlaceholderText("检索套餐…")
        self.entry_package_search.setClearButtonEnabled(True)
        self.entry_package_search.setFixedWidth(150)
        self.entry_package_search.textChanged.connect(self._refresh_entry_packages)
        self._setup_package_completer()
        # 两行都从左排起、长度接近（约 620 / 610），右端自然收尾：
        # 之前用 stretch 把两组顶到两边，中间留出一大片空白，看着像断开的两块。
        # 现在三个单值框统一 150，行尾各留 stretch 兜住多余宽度，两行左对齐、右端基本齐平。
        head_row = QHBoxLayout()
        head_row.setSpacing(8)
        head_row.addWidget(QLabel("日期"))
        head_row.addWidget(self.date_edit)
        head_row.addSpacing(16)
        head_row.addWidget(QLabel("台账类型"))
        head_row.addWidget(self.channel_combo)
        head_row.addSpacing(16)
        head_row.addWidget(QLabel("姓名"))
        head_row.addWidget(self.name_edit)
        head_row.addStretch(1)
        basic_layout.addLayout(head_row)

        package_row = QHBoxLayout()
        package_row.setSpacing(8)
        package_row.setContentsMargins(0, 0, 0, 0)
        package_row.addWidget(QLabel("套餐模板"))
        package_row.addWidget(self.package_combo, 0)
        package_row.addWidget(self.apply_package_button, 0)
        package_row.addWidget(self.cancel_package_button, 0)
        # 检索套餐：紧跟在「套用」后面，规则与明细区的「检索项目」一致——
        # 输入汉字或拼音首字母都能筛，只留下匹配的套餐，命中就直接停在第一项。
        package_row.addWidget(self.entry_package_search, 0)
        package_row.addStretch(1)
        basic_layout.addLayout(package_row)
        layout.addWidget(basic)

        items_card = make_card()
        items_layout = QVBoxLayout(items_card)
        items_layout.setContentsMargins(16, 13, 16, 13)
        items_layout.setSpacing(12)
        section = QHBoxLayout()
        section_title = QLabel("体检项目明细")
        section_title.setObjectName("sectionTitle")
        section.addWidget(section_title)
        # 折后提示从录入行挪到标题行：录入行要腾出位置放「检索项目」
        self.line_preview = QLabel("折后金额可手动修改")
        self.line_preview.setObjectName("amountPreview")
        section.addWidget(self.line_preview)
        section.addStretch()
        section.addWidget(QLabel("折后金额按每个人的折扣比例手填，本页可针对当前记录临时调整"))
        items_layout.addLayout(section)

        picker = QGridLayout()
        picker.setHorizontalSpacing(8)
        picker.setVerticalSpacing(8)
        picker.setColumnStretch(1, 1)  # 只有"项目"下拉可伸展，其余字段按内容宽度
        for col in (0, 2, 4, 6, 8):
            picker.setColumnStretch(col, 0)
        picker.setColumnMinimumWidth(3, 80)   # 数量
        picker.setColumnMinimumWidth(5, 120)  # 单价（医保/标准定价）
        picker.setColumnMinimumWidth(7, 130)  # 实收（实际收多少）
        picker.setColumnMinimumWidth(9, 130)  # 折后金额
        label_align = Qt.AlignRight | Qt.AlignVCenter  # 标签右对齐，紧贴右侧输入框
        self.item_combo = QComboBox()
        self.quantity_spin = QSpinBox()
        self.quantity_spin.setRange(1, 99)
        self.quantity_spin.setValue(1)
        self.price_spin = QDoubleSpinBox()
        self.price_spin.setRange(0, 9999999.99)
        self.price_spin.setDecimals(2)
        self.price_spin.setSuffix(" 元")
        # 折后金额＝给检查科室的诊断费/返款，由人直接填：
        # 每个人的折扣比例不同，软件算不出来，也不该拿它反推单价。
        self.final_spin = QDoubleSpinBox()
        self.final_spin.setRange(0, 9999999.99)
        self.final_spin.setDecimals(2)
        self.final_spin.setSuffix(" 元")
        # 实收：这一行实际收多少钱。单价是价格表里的定价（医保/标准价），
        # 不参与医保的检查实际收费更低，所以实收不能由单价推出来，要能单独改。
        # 默认跟着「单价 × 数量」走，人一旦改过就不再自动跟随。
        self.charge_spin = QDoubleSpinBox()
        self.charge_spin.setRange(0, 9999999.99)
        self.charge_spin.setDecimals(2)
        self.charge_spin.setSuffix(" 元")
        self.charge_spin.setToolTip(
            "这一行实际收多少钱。默认等于单价×数量；不走医保的项目可以改低，改过之后不再自动跟随。")
        self._charge_manual = False
        self._syncing_charge = False
        self.charge_spin.valueChanged.connect(self._on_charge_value_changed)
        self.price_spin.valueChanged.connect(self._sync_charge_from_price)
        self.quantity_spin.valueChanged.connect(self._sync_charge_from_price)
        picker.addWidget(QLabel("项目"), 0, 0, label_align)
        picker.addWidget(self.item_combo, 0, 1)
        picker.addWidget(QLabel("数量"), 0, 2, label_align)
        picker.addWidget(self.quantity_spin, 0, 3)
        picker.addWidget(QLabel("单价"), 0, 4, label_align)
        picker.addWidget(self.price_spin, 0, 5)
        picker.addWidget(QLabel("实收"), 0, 6, label_align)
        picker.addWidget(self.charge_spin, 0, 7)
        picker.addWidget(QLabel("折后金额"), 0, 8, label_align)
        picker.addWidget(self.final_spin, 0, 9)
        # 检索项目紧跟折后金额：录完一项可以直接接着筛下一项，不必把视线挪到按钮行
        picker.addWidget(QLabel("检索项目"), 0, 10, label_align)
        self.entry_item_search = QLineEdit()
        self.entry_item_search.setPlaceholderText("输入名称筛选项目…")
        self.entry_item_search.setClearButtonEnabled(True)
        self.entry_item_search.setFixedWidth(150)
        self.entry_item_search.textChanged.connect(self._refresh_entry_item_prices)
        picker.addWidget(self.entry_item_search, 0, 11)
        items_layout.addLayout(picker)

        actions = QHBoxLayout()
        self.add_line_button = primary_button("添加项目")
        self.add_line_button.clicked.connect(self.add_entry_line)
        self.update_line_button = QPushButton("更新选中行")
        self.update_line_button.clicked.connect(self.update_entry_line)
        self.remove_line_button = QPushButton("移除选中行")
        self.remove_line_button.setObjectName("dangerButton")
        self.remove_line_button.clicked.connect(self.remove_entry_line)
        actions.addWidget(self.add_line_button)
        actions.addWidget(self.update_line_button)
        actions.addWidget(self.remove_line_button)
        actions.addStretch()
        # 单位从上方表单下移到这里（与套餐模板换位）
        actions.addWidget(QLabel("单位"))
        self.unit_edit.setMinimumWidth(280)
        actions.addWidget(self.unit_edit, 1)
        items_layout.addLayout(actions)

        self.entry_table = QTableWidget(0, 6)
        self.entry_table.setHorizontalHeaderLabels(
            ("项目", "数量", "单价", "实收", "折后金额", "录入人"))
        self.entry_table.horizontalHeaderItem(2).setToolTip("价格表里的定价（医保/标准价）")
        self.entry_table.horizontalHeaderItem(3).setToolTip(
            "这一行实际收的钱。套餐内的行含在套餐价里，不单独计。")
        self.entry_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.entry_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.entry_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.entry_table.setAlternatingRowColors(True)
        self.entry_table.verticalHeader().setVisible(False)
        self.entry_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 6):
            self.entry_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.entry_table.itemSelectionChanged.connect(self.load_selected_entry_line)
        self.entry_table.itemSelectionChanged.connect(self._sync_line_buttons)
        self.entry_table.setMinimumHeight(120)
        items_layout.addWidget(self.entry_table, 1)
        layout.addWidget(items_card, 1)

        footer = make_card()
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(16, 10, 16, 10)
        self.total_label = QLabel("实收 ¥0.00 ｜ 折后 ¥0.00")
        self.total_label.setObjectName("totalAmount")
        footer_layout.addWidget(self.total_label)
        self.autosave_label = QLabel("自动保存：已开启")
        self.autosave_label.setObjectName("autosaveLabel")
        footer_layout.addWidget(self.autosave_label)
        footer_layout.addStretch()
        new_button = QPushButton("清空 / 新建")
        new_button.clicked.connect(self.confirm_new_record)
        self.save_entry_button = primary_button("立即保存")
        self.save_entry_button.clicked.connect(self.manual_save_record)
        footer_layout.addWidget(new_button)
        footer_layout.addWidget(self.save_entry_button)
        layout.addWidget(footer)

        self.item_combo.currentIndexChanged.connect(self.on_entry_item_changed)
        self.quantity_spin.valueChanged.connect(self.update_line_preview)
        self.price_spin.valueChanged.connect(self.update_line_preview)
        self.final_spin.valueChanged.connect(self.update_line_preview)
        self.final_spin.valueChanged.connect(self.on_final_amount_edited)
        self.date_edit.dateChanged.connect(self.mark_entry_dirty)
        self.channel_combo.currentIndexChanged.connect(self.mark_entry_dirty)
        self.unit_edit.textChanged.connect(self.mark_entry_dirty)
        self.name_edit.textChanged.connect(self.mark_entry_dirty)
        self.item_combo.currentIndexChanged.connect(self.mark_entry_dirty)
        self.quantity_spin.valueChanged.connect(self.mark_entry_dirty)
        self.price_spin.valueChanged.connect(self.mark_entry_dirty)
        self.final_spin.valueChanged.connect(self.mark_entry_dirty)
        self.final_spin.valueChanged.connect(self.mark_entry_dirty)
        return tab

    def _table_title_row(self, title, table, table_name=None):
        """表格上方的标题行：左侧标题，最右侧是统一的「全屏查看」按钮。"""
        row = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("sectionTitle")
        row.addWidget(label)
        row.addStretch()
        row.addWidget(fullscreen_button(
            lambda: self.open_fullscreen_table(table, table_name or title)))
        return row

    def open_fullscreen_table(self, table, title):
        """在等大的二级窗口中查看整张表格；关闭后表格回到原布局。"""
        dialog = FullScreenTableDialog(table, title, self)
        try:
            dialog.exec()
        finally:
            dialog.restore_table()

    def _build_query_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        filters = make_card()
        filter_layout = QGridLayout(filters)
        filter_layout.setContentsMargins(18, 16, 18, 16)
        self.keyword_edit = QLineEdit()
        # 提示要与实际能力一致：现在单位、姓名、套餐名、明细项目名都能搜
        self.keyword_edit.setPlaceholderText("按单位 / 姓名 / 套餐 / 项目搜索")
        self.query_channel = QComboBox()
        self.query_channel.addItem("全部台账")
        self.query_channel.addItems(CHANNELS)
        self.query_start = TodayJumpDateEdit(QDate(1900, 1, 1))
        self.query_start.setDisplayFormat("yyyy-MM-dd")
        self.query_end = TodayJumpDateEdit(QDate(9999, 12, 31))
        self.query_end.setDisplayFormat("yyyy-MM-dd")
        search_button = primary_button("查询")
        search_button.clicked.connect(self.refresh_records)
        reset_button = QPushButton("重置")
        reset_button.clicked.connect(self.reset_query)
        filter_layout.addWidget(QLabel("关键字"), 0, 0)
        filter_layout.addWidget(self.keyword_edit, 0, 1)
        filter_layout.addWidget(QLabel("台账类型"), 0, 2)
        filter_layout.addWidget(self.query_channel, 0, 3)
        filter_layout.addWidget(QLabel("开始日期"), 0, 4)
        filter_layout.addWidget(self.query_start, 0, 5)
        filter_layout.addWidget(QLabel("结束日期"), 0, 6)
        filter_layout.addWidget(self.query_end, 0, 7)
        filter_layout.addWidget(search_button, 0, 8)
        filter_layout.addWidget(reset_button, 0, 9)
        filter_layout.setColumnStretch(1, 1)
        layout.addWidget(filters)
        self.keyword_edit.returnPressed.connect(self.refresh_records)

        table_card = make_card()
        table_layout = QVBoxLayout(table_card)
        table_card_layout = table_layout
        table_card_layout.setContentsMargins(18, 16, 18, 16)
        self.query_table = QTableWidget(0, 10)
        self.query_table.setHorizontalHeaderLabels(
            ("编号", "日期", "台账类型", "单位 / 套餐", "姓名", "项目数",
             "实收", "折后合计", "记账人", "最近修改"))
        self.query_table.horizontalHeaderItem(3).setToolTip(
            "登记时填的单位；单位为空时显示这一步套用的套餐名，两者都有时写成「单位（套餐）」。")
        self.query_table.horizontalHeaderItem(6).setToolTip(
            "病人实际交的钱：套了带实收金额的套餐就按套餐价，否则是各项目「单价 × 数量」合计。")
        # 过去叫「返款合计」，前台看不出是哪笔钱：它就是各行折后金额之和，
        # 也就是给检查科室的诊断费/返款，与病人交的「实收」不是一回事。
        self.query_table.horizontalHeaderItem(7).setToolTip(
            "各行折后金额之和 = 给检查科室的诊断费/返款，与「实收」不是一回事。")
        self.query_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.query_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.query_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.query_table.setAlternatingRowColors(True)
        self.query_table.verticalHeader().setVisible(False)
        # 只有「单位 / 套餐」吃剩余宽度；「最近修改」按内容给足，否则
        # "李刻勤 2026-11-09 18:05:44" 会被截成省略号，看不出谁什么时候改的。
        query_header = self.query_table.horizontalHeader()
        query_header.setSectionResizeMode(3, QHeaderView.Stretch)
        query_header.setSectionResizeMode(9, QHeaderView.ResizeToContents)
        query_header.setStretchLastSection(False)
        self.query_table.doubleClicked.connect(lambda _index: self.edit_selected_record())
        table_card_layout.addLayout(self._table_title_row("记录列表", self.query_table))
        table_card_layout.addWidget(self.query_table, 1)

        bottom = QHBoxLayout()
        self.query_summary = QLabel("共 0 条，合计 ¥0.00")
        self.query_summary.setObjectName("summaryLabel")
        bottom.addWidget(self.query_summary)
        bottom.addStretch()
        edit_button = primary_button("查看 / 修改")
        edit_button.clicked.connect(self.edit_selected_record)
        delete_button = QPushButton("删除")
        delete_button.setObjectName("dangerButton")
        delete_button.clicked.connect(self.delete_selected_record)
        export_button = QPushButton("导出筛选结果")
        export_button.clicked.connect(self.export_query_records)
        bottom.addWidget(edit_button)
        bottom.addWidget(delete_button)
        bottom.addWidget(export_button)
        table_card_layout.addLayout(bottom)
        layout.addWidget(table_card, 1)
        # 日期一改就按新范围重查。以前必须点「查询」：一旦忘了点，或者点的时候
        # 光标还停在日期框里、文本没提交，就会出现"框里写着 5 号、列表却是 4 号
        # 的数据"。让"看到的日期"和"查的日期"永远是同一个。
        self._query_refresh_timer = QTimer(self)
        self._query_refresh_timer.setSingleShot(True)
        self._query_refresh_timer.setInterval(250)   # 连点上下箭头时只查最后一次
        self._query_refresh_timer.timeout.connect(self.refresh_records)
        self.query_start.dateChanged.connect(lambda _date: self._query_refresh_timer.start())
        self.query_end.dateChanged.connect(lambda _date: self._query_refresh_timer.start())
        return tab

    def _build_stats_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)
        # v2 把控件从 22px 提到 30px 后，1240×680 下统计页三张表会多占约 8px；
        # 这里把卡片间距与内边距各收一点，保证三表仍首屏可见（见 test_theme_navy）。
        layout.setSpacing(6)

        filter_card = make_card()
        filter_layout = QGridLayout(filter_card)
        filter_layout.setContentsMargins(18, 9, 18, 9)
        self.stats_start = TodayJumpDateEdit(QDate.currentDate().addDays(-30))
        self.stats_start.setDisplayFormat("yyyy-MM-dd")
        self.stats_end = TodayJumpDateEdit(QDate.currentDate())
        self.stats_end.setDisplayFormat("yyyy-MM-dd")
        self.stats_month_edit = TodayJumpDateEdit(QDate.currentDate())
        self.stats_month_edit.setDisplayFormat("yyyy-MM")
        self.stats_channel = QComboBox()
        # 标签与日期框成对紧挨排布，避免网格均分宽度把两者拉开
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        filter_row.addWidget(QLabel("开始日期"))
        filter_row.addWidget(self.stats_start)
        filter_row.addSpacing(18)
        filter_row.addWidget(QLabel("结束日期"))
        filter_row.addWidget(self.stats_end)
        filter_row.addSpacing(18)
        filter_row.addWidget(QLabel("台账类型"))
        filter_row.addWidget(self.stats_channel)
        quick = QHBoxLayout()
        for text, days in (("今日", "today"), ("近 7 天", 7), ("近 30 天", 30),
                           ("上月", "last"), ("全部", 0)):
            button = QPushButton(text)
            button.clicked.connect(lambda _checked=False, d=days: self.apply_stats_range(d))
            quick.addWidget(button)
        filter_layout.addLayout(quick, 1, 0, 1, 7)
        run_button = primary_button("统计")
        run_button.clicked.connect(self.refresh_stats)
        filter_row.addStretch()
        filter_row.addWidget(run_button)
        filter_layout.addLayout(filter_row, 0, 0, 1, 7)
        layout.addWidget(filter_card)

        summary_card = make_card()
        summary_layout = QHBoxLayout(summary_card)
        summary_layout.setContentsMargins(18, 10, 18, 10)
        self.stats_summary = QLabel("共 0 笔  ·  实收合计 ¥0.00  ·  折后合计 ¥0.00")
        self.stats_summary.setObjectName("summaryLabel")
        summary_layout.addWidget(self.stats_summary)
        summary_layout.addStretch()
        export_stats_button = QPushButton("导出统计 Excel")
        export_stats_button.clicked.connect(self.export_stats)
        summary_layout.addWidget(export_stats_button)
        self.pending_button = QPushButton("待查核对")
        self.pending_button.setToolTip("金额可疑但已入账的记录，逐笔确认后才算真正对清")
        self.pending_button.clicked.connect(self.open_pending_records)
        summary_layout.addWidget(self.pending_button)
        self.verify_button = QPushButton("账目自检")
        self.verify_button.setToolTip("按记账人核对这段时间的账目，只统计实收金额")
        self.verify_button.clicked.connect(self.verify_books)
        summary_layout.addWidget(self.verify_button)
        layout.addWidget(summary_card)

        item_card = make_card()
        item_layout = QVBoxLayout(item_card)
        item_layout.setContentsMargins(18, 12, 18, 12)
        # 项目层不出现实收：实收是整单的钱（套餐账就一个打包价），摊到项目上
        # 只会摊出"化验 77.94"这种不是任何真实收入的数字，前台没法对账。
        # 实收看顶部合计和「按月汇总」两张，都是整单金额。
        self.stats_item_table = QTableWidget(0, 4)
        self.stats_item_table.setHorizontalHeaderLabels(
            ("项目", "笔数", "数量合计", "折后合计（元）"))
        # 「笔数」是含该项目的台账条数。同一单里有多个项目时，每个项目各记一笔，
        # 所以各项目笔数相加会大于顶部「共 N 笔」——这是项目维度的正常读法。
        self.stats_item_table.horizontalHeaderItem(1).setToolTip(
            "含该项目的台账条数（同一单里该项目出现多行只算 1 笔）。\n"
            "一条台账通常包含多个项目，因此各项目笔数相加会大于顶部总笔数。")
        self.stats_item_table.verticalHeader().setVisible(False)
        self.stats_item_table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
        self.stats_item_table.setAlternatingRowColors(True)
        self.stats_item_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.stats_item_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.stats_item_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.stats_item_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        # 只剩 4 列时，第 0 列用 Stretch 会把整个表宽吃掉（项目名两三个字，
        # 右边一大片空白）。改成固定 220，其余按内容自适应，多余宽度留在最右。
        item_header = self.stats_item_table.horizontalHeader()
        item_header.setSectionResizeMode(0, QHeaderView.Interactive)
        item_header.resizeSection(0, 320)
        item_header.setStretchLastSection(False)
        for col in range(1, 4):
            item_header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.stats_item_table.setMinimumHeight(60)
        # 合计放在标题行而不是表格最后一行：项目一多，表格里那行合计总被裁在框外，
        # 放到标题上就永远看得见，也省出一行给项目。
        self.stats_item_total = QLabel("合计 0 笔 ｜ 折后 ¥0.00")
        self.stats_item_total.setObjectName("summaryLabel")
        item_title = QHBoxLayout()
        item_title_label = QLabel("各项目汇总")
        item_title_label.setObjectName("sectionTitle")
        item_title.addWidget(item_title_label)
        item_title.addStretch()
        item_title.addWidget(self.stats_item_total)
        item_title.addSpacing(12)
        item_title.addWidget(fullscreen_button(
            lambda: self.open_fullscreen_table(self.stats_item_table, "各项目汇总")))
        item_layout.addLayout(item_title)
        item_layout.addWidget(self.stats_item_table, 1)
        # 只剩两张表：项目表通常十几行、按月表一两行，4:1 分纵向空间。
        layout.addWidget(item_card, 4)

        month_card = make_card()
        month_layout = QVBoxLayout(month_card)
        month_layout.setContentsMargins(18, 12, 18, 12)
        self.stats_month_table = QTableWidget(0, 4)
        self.stats_month_table.setHorizontalHeaderLabels(
            ("月份", "笔数", "实收合计（元）", "折后合计（元）"))
        self.stats_month_table.horizontalHeaderItem(2).setToolTip(
            "当月各条账实收金额之和（套餐打包价优先，没有则按单价 × 数量）。")
        self.stats_month_table.verticalHeader().setVisible(False)
        self.stats_month_table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
        self.stats_month_table.setAlternatingRowColors(True)
        self.stats_month_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.stats_month_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        # 月份列同理：撑满会把"2026-11"和后面的数字拉得天各一方，给固定宽度
        month_header = self.stats_month_table.horizontalHeader()
        month_header.setSectionResizeMode(0, QHeaderView.Interactive)
        month_header.resizeSection(0, 320)
        month_header.setStretchLastSection(False)
        for col in range(1, 4):
            self.stats_month_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        # 最小高必须容得下「表头 + 一整行」：表头实测 39px、行高 30px，
        # 原来给 60 时视口只剩 21px，按月汇总连一行都显不出来，看起来像"只有表头"。
        self.stats_month_table.setMinimumHeight(92)
        month_layout.addLayout(self._table_title_row("按月汇总", self.stats_month_table))
        month_layout.addWidget(self.stats_month_table, 1)
        # 按月汇总通常只有 1~3 行，给 1 份；最小高抬到"容得下一整行"。
        layout.addWidget(month_card, 1)

        # 同查询页：改日期立刻按新范围重算，不依赖用户记得点「统计」
        self._stats_refresh_timer = QTimer(self)
        self._stats_refresh_timer.setSingleShot(True)
        self._stats_refresh_timer.setInterval(250)
        self._stats_refresh_timer.timeout.connect(self.refresh_stats)
        self.stats_start.dateChanged.connect(lambda _date: self._stats_refresh_timer.start())
        self.stats_end.dateChanged.connect(lambda _date: self._stats_refresh_timer.start())
        # 不用滚动页：两张表都必须在首屏可见（哪怕矮）。表格内部各自滚动，
        # 需要放大看时用标题行的「全屏查看」。
        return tab

    def _build_price_tab(self):
        """价格与项目设置：上「体检项目与默认价格」，下「台账类型」。

        套餐模板已拆成独立栏目（见 _build_package_tab）。这里两个板块上下排：
        并排试过，七列价目表在右半栏里连"状态/操作"都露不出来，左栏的标题和
        按钮也被挤成半个字——同页不等于必须并排。
        """
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        # ---- 上：体检项目与默认价格 ----
        price_card = make_card()
        price_layout = QVBoxLayout(price_card)
        price_layout.setContentsMargins(18, 16, 18, 16)
        price_layout.setSpacing(8)
        price_title_row = QHBoxLayout()
        price_title = QLabel("体检项目与默认价格")
        price_title.setObjectName("sectionTitle")
        price_title_row.addWidget(price_title)
        price_title_row.addStretch()
        self.item_search = QLineEdit()
        self.item_search.setPlaceholderText("搜索项目名称…")
        self.item_search.setClearButtonEnabled(True)
        self.item_search.setFixedWidth(180)
        self.item_search.textChanged.connect(lambda text: self._filter_name_table(self.price_table, text))
        price_title_row.addWidget(self.item_search)
        add_item_button = primary_button("新增项目")
        add_item_button.clicked.connect(self.add_item_dialog)
        price_title_row.addWidget(add_item_button)
        price_title_row.addWidget(fullscreen_button(
            lambda: self.open_fullscreen_table(self.price_table, "体检项目与默认价格")))
        price_layout.addLayout(price_title_row)
        price_hint = QLabel(
            "这里维护项目的默认单价与默认数量，用于登记时自动带出。"
            "给检查科室的折后金额（诊断费/返款）每人折扣比例不同，不再设默认值，"
            "登记时在明细里直接填。这里改的是默认价，已记录的账和历史价都不受影响。"
        )
        price_hint.setWordWrap(True)
        price_layout.addWidget(price_hint)
        self.price_table = QTableWidget(0, 5)
        self.price_table.setHorizontalHeaderLabels(
            ("项目", "默认单价（元）", "数量（份/次）", "状态", "操作")
        )
        self.price_table.verticalHeader().setVisible(False)
        self.price_table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
        self.price_table.setAlternatingRowColors(True)
        self.price_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.price_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        header = self.price_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        for col in (1, 2, 3):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.Fixed)
        header.setStretchLastSection(False)
        self.price_table.setColumnWidth(0, 200)
        self.price_table.setColumnWidth(4, 208)
        # 最小高 300：小屏下布局会把表格压到最小高，240 时最后一行只露半截
        self.price_table.setMinimumHeight(300)
        price_layout.addWidget(self.price_table, 1)
        price_buttons = QHBoxLayout()
        price_buttons.addStretch()
        reset_button = QPushButton("恢复模板默认值")
        reset_button.clicked.connect(self.reset_prices)
        save_button = primary_button("保存价格设置")
        save_button.clicked.connect(self.save_prices)
        price_buttons.addWidget(reset_button)
        price_buttons.addWidget(save_button)
        price_layout.addLayout(price_buttons)
        layout.addWidget(price_card, 1)

        # ---- 下：台账类型 ----
        channel_card = make_card()
        channel_layout = QVBoxLayout(channel_card)
        channel_layout.setContentsMargins(18, 14, 18, 14)
        channel_layout.setSpacing(8)
        channel_title_row = QHBoxLayout()
        channel_title = QLabel("台账类型")
        channel_title.setObjectName("sectionTitle")
        channel_title_row.addWidget(channel_title)
        channel_title_row.addStretch()
        self.channel_search = QLineEdit()
        self.channel_search.setPlaceholderText("搜索类型名称…")
        self.channel_search.setClearButtonEnabled(True)
        self.channel_search.setFixedWidth(180)
        self.channel_search.textChanged.connect(lambda text: self._filter_name_table(self.channel_table, text))
        channel_title_row.addWidget(self.channel_search)
        add_channel_button = primary_button("新增台账类型")
        add_channel_button.clicked.connect(self.add_channel_dialog)
        channel_title_row.addWidget(add_channel_button)
        channel_title_row.addWidget(fullscreen_button(
            lambda: self.open_fullscreen_table(self.channel_table, "台账类型")))
        channel_title.setToolTip(
            "模板原有 5 类始终保留导出工作表；新增类型导出时追加工作表。"
            "停用后不再用于新增台账，历史记录保持不变。")
        channel_layout.addLayout(channel_title_row)
        self.channel_table = QTableWidget(0, 3)
        self.channel_table.setHorizontalHeaderLabels(("类型", "状态", "操作"))
        self.channel_table.verticalHeader().setVisible(False)
        self.channel_table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
        self.channel_table.setAlternatingRowColors(True)
        self.channel_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.channel_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.channel_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.channel_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.channel_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.channel_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.channel_table.horizontalHeader().setStretchLastSection(False)
        self.channel_table.setMinimumHeight(190)
        self.channel_table.setMaximumHeight(190)
        channel_layout.addWidget(self.channel_table)
        layout.addWidget(channel_card, 0)
        return make_scroll_page(tab)

    def _build_package_tab(self):
        """套餐模板独立栏目：一屏看清每个套餐包含哪些项目。

        登记页的套餐下拉、套用按钮都读这里的同一份数据（db.get_packages）。
        """
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        card = make_card()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(10)
        title_row = QHBoxLayout()
        title = QLabel("套餐模板")
        title.setObjectName("sectionTitle")
        title_row.addWidget(title)
        title_row.addStretch()
        # 搜索框按"套餐名 + 包含项目"匹配：既能按名字找，也能查"哪些套餐含彩超"
        self.package_search = QLineEdit()
        self.package_search.setPlaceholderText("搜索套餐或项目…")
        self.package_search.setClearButtonEnabled(True)
        self.package_search.setFixedWidth(220)
        self.package_search.textChanged.connect(self._filter_package_table)
        title_row.addWidget(self.package_search)
        add_package_button = primary_button("新增套餐")
        add_package_button.clicked.connect(self.add_package_dialog)
        title_row.addWidget(add_package_button)
        title_row.addWidget(fullscreen_button(
            lambda: self.open_fullscreen_table(self.package_table, "套餐模板")))
        card_layout.addLayout(title_row)
        package_hint = QLabel(
            "把常用项目组合存成套餐，登记时选套餐点「套用」就能一次带入全部项目。"
            "套餐里的单价与折后金额是套餐自己的价，改这里或改默认价都互不影响；"
            "留空才跟随默认价。改套餐、停用、删除都不会影响已记录的账目。"
        )
        package_hint.setWordWrap(True)
        card_layout.addWidget(package_hint)
        self.package_table = QTableWidget(0, 5)
        self.package_table.setHorizontalHeaderLabels(
            ("套餐名称", "包含项目", "实收金额", "状态", "操作"))
        self.package_table.verticalHeader().setVisible(False)
        self.package_table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
        self.package_table.setAlternatingRowColors(True)
        self.package_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.package_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.package_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        package_header = self.package_table.horizontalHeader()
        package_header.setSectionResizeMode(0, QHeaderView.Fixed)
        package_header.setSectionResizeMode(1, QHeaderView.Stretch)
        package_header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        package_header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        package_header.setSectionResizeMode(4, QHeaderView.Fixed)
        package_header.setStretchLastSection(False)
        self.package_table.setColumnWidth(0, 220)
        self.package_table.setColumnWidth(4, 232)
        self.package_table.setMinimumHeight(320)
        card_layout.addWidget(self.package_table, 1)
        # 搜索一个都不匹配时，光看空表格会以为套餐被删光了，给一句提示
        self.package_empty_hint = QLabel("没有匹配的套餐，换个关键词，或点搜索框右侧的 × 清空。")
        self.package_empty_hint.setObjectName("subtitle")
        self.package_empty_hint.setWordWrap(True)
        self.package_empty_hint.setVisible(False)
        card_layout.addWidget(self.package_empty_hint)
        layout.addWidget(card, 1)
        return make_scroll_page(tab)

    def _build_data_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        export_card = make_card()
        export_layout = QVBoxLayout(export_card)
        export_layout.setContentsMargins(20, 18, 20, 18)
        title = QLabel("按原 Excel 模板导出")
        title.setObjectName("sectionTitle")
        export_layout.addWidget(title)
        export_layout.addWidget(QLabel("导出保留原模板 5 个工作表和 55 列结构；自定义台账类型与项目会自动追加对应工作表和列。"))
        form = QFormLayout()
        self.export_channel = QComboBox()
        self.export_channel.addItem("全部台账")
        self.export_channel.addItems(CHANNELS)
        # 只有 6 个短选项，不设上限会被表单拉到上千像素宽，与右边的日期框
        # （固定约 196px）形成 5–8 倍的失衡比例。
        self.export_channel.setMaximumWidth(240)
        date_row = QHBoxLayout()
        self.export_start = TodayJumpDateEdit(QDate(1900, 1, 1))
        self.export_start.setDisplayFormat("yyyy-MM-dd")
        self.export_end = TodayJumpDateEdit(QDate(9999, 12, 31))
        self.export_end.setDisplayFormat("yyyy-MM-dd")
        date_row.addWidget(self.export_start)
        date_row.addWidget(QLabel("至"))
        date_row.addWidget(self.export_end)
        date_row.addStretch()
        self.export_path = QLineEdit()
        self.export_path.setPlaceholderText("请选择导出文件位置")
        browse = QPushButton("浏览…")
        browse.clicked.connect(self.choose_export_path)
        path_row = QHBoxLayout()
        path_row.addWidget(self.export_path, 1)
        path_row.addWidget(browse)
        form.addRow("台账类型", self.export_channel)
        form.addRow("日期范围", date_row)
        form.addRow("保存位置", path_row)
        export_layout.addLayout(form)
        export_button = primary_button("导出 Excel")
        export_button.clicked.connect(self.export_data_tab_records)
        export_layout.addWidget(export_button, 0, Qt.AlignRight)
        layout.addWidget(export_card)

        data_card = make_card()
        data_row = QHBoxLayout(data_card)
        data_row.setContentsMargins(20, 18, 20, 18)
        data_row.setSpacing(20)
        data_layout = QVBoxLayout()
        title = QLabel("本机数据与备份")
        title.setObjectName("sectionTitle")
        data_layout.addWidget(title)
        data_layout.addWidget(QLabel(str(self.db.path)))
        data_layout.addWidget(QLabel("价格、台账和项目明细均保存在本机 SQLite 数据库中，无需联网。建议定期备份数据库文件。"))
        row = QHBoxLayout()
        open_button = QPushButton("打开数据目录")
        open_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.db.path.parent))))
        backup_folder = backup_directory(self.db.path)
        auto_button = QPushButton("打开备份目录")
        auto_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(backup_folder))))
        backup_button = primary_button("备份数据库")
        backup_button.clicked.connect(self.backup_database)
        row.addWidget(open_button)
        row.addWidget(auto_button)
        row.addWidget(backup_button)
        row.addStretch()
        data_layout.addLayout(row)

        # 自动备份的状态要能看见：用户知道"最坏能回到哪天"，才敢放心录。
        self.auto_backup_label = QLabel()
        self.auto_backup_label.setObjectName("devNote")
        self.auto_backup_label.setWordWrap(True)
        data_layout.addWidget(self.auto_backup_label)
        self._refresh_backup_hint()
        data_row.addLayout(data_layout, 1)
        # 开发者署名（右侧空白处，低调灰字）
        sign_box = QVBoxLayout()
        sign_box.addStretch()
        note = QLabel("本软件为内部使用，严禁外传")
        note.setObjectName("devNote")
        note.setAlignment(Qt.AlignRight | Qt.AlignBottom)
        signer = QLabel("体检中心：李刻勤，工号500")
        signer.setObjectName("devNote")
        signer.setAlignment(Qt.AlignRight | Qt.AlignBottom)
        sign_box.addWidget(note)
        sign_box.addWidget(signer)
        data_row.addLayout(sign_box)
        layout.addWidget(data_card)
        layout.addStretch()
        return tab

    def _refresh_entry_item_prices(self, extra_codes=()):
        """刷新登记页项目下拉。停用项目默认不出现；extra_codes 用于打开含停用项目的历史台账时临时放行。"""
        current = self.item_combo.currentData()
        items = self.db.get_items()
        self.item_enabled = {item["code"]: item["enabled"] for item in items}
        extra = set(extra_codes)
        keyword = self.entry_item_search.text().strip().lower() if hasattr(self, "entry_item_search") else ""
        if keyword:
            items = [item for item in items if keyword in item["name"].lower()]
        self.item_combo.blockSignals(True)
        self.item_combo.clear()
        for item in items:
            if not item["enabled"] and item["code"] not in extra:
                continue
            display = item["name"] if item["enabled"] else f'{item["name"]}（已停用）'
            self.item_combo.addItem(display, item["code"])
        index = self.item_combo.findData(current)
        self.item_combo.setCurrentIndex(max(0, index))
        self.item_combo.blockSignals(False)
        self.on_entry_item_changed()

    def on_entry_item_changed(self):
        # 换了项目就回到默认跟随：实收 = 单价 × 数量（用户可以再改）
        self._charge_manual = False
        code = self.item_combo.currentData()
        item = next((x for x in self.db.get_items() if x["code"] == code), None)
        if item:
            self.price_spin.setValue(item["price_cents"] / 100)
            default_quantity = int(item.get("default_quantity", 1) or 1)
            if default_quantity > 0:
                self.quantity_spin.setValue(default_quantity)
        self.update_line_preview()

    def update_line_preview(self):
        """折后金额由人直接填，这里只把当前值显示出来，不做任何换算。"""
        if self.syncing_line:
            return
        amount = cents(self.final_spin.value())
        self._set_line_hint(
            f"折后 {money(amount)}",
            tip="折后金额＝给检查科室的诊断费/返款。每个人的折扣比例不同，"
                "填多少入库就是多少；软件不按单价或数量反算。")

    def _set_line_hint(self, text, warning=False, tip=""):
        """折后金额栏旁的提示：平时显示实时数值，反推不整除时说明差额。

        这里刻意只放短文本：网格第 10 列实测只有 145px，而
        「折后 = ¥1,234.56」这类文案要留足宽度，一旦字数超了
        QLabel 会把尾巴裁掉（不是省略号，是硬切）。完整算法写在页面右上角
        说明与 tooltip 里，标签本身只负责"现在折后是多少"。
        """
        self.line_preview.setText(text)
        self.line_preview.setStyleSheet(f"color: {STATUS_PENDING};" if warning else "")
        self.line_preview.setToolTip(tip)

    def on_final_amount_edited(self):
        """折后金额直接采用输入值。

        v1.12 起不再「÷数量反推每份返款」，也就不存在"除不尽"的差额——
        填 100 就存 100，界面显示多少库里就是多少。
        """
        if self.syncing_line:
            return
        self.update_line_preview()

    def _on_charge_value_changed(self, _value):
        """用户手改实收：从此不再跟着单价自动变。"""
        if not self._syncing_charge:
            self._charge_manual = True
            self.update_line_preview()

    def _sync_charge_from_price(self, _value=None):
        """单价或数量变了：实收若没被手改过，就跟着重算。"""
        if self._charge_manual:
            return
        blocker = QSignalBlocker(self.charge_spin)
        self._syncing_charge = True
        try:
            self.charge_spin.setValue(self.price_spin.value() * self.quantity_spin.value())
        finally:
            self._syncing_charge = False
            del blocker
        self.update_line_preview()

    def _apply_default_charge(self):
        """换项目后回到"实收 = 单价 × 数量"的跟随状态。"""
        self._charge_manual = False
        self._sync_charge_from_price()

    def _reset_charge_limits(self):
        """把实收 / 折后输入框的下限复位为 0。

        回填冲销账时下限被临时放开成负数；换行、新建、清空之后必须复位，
        否则下一笔就也能直接输负数了。
        """
        self.charge_spin.setMinimum(0.0)
        self.final_spin.setMinimum(0.0)

    def _current_line(self):
        return {
            "code": self.item_combo.currentData(),
            "quantity": self.quantity_spin.value(),
            "unit_price_cents": cents(self.price_spin.value()),
            # 这一行实收：默认跟「单价 × 数量」，但允许单独改低
            # （不走医保的检查，实际收费比医保定价便宜）。
            "charge_cents": cents(self.charge_spin.value()),
            "final_amount_cents": cents(self.final_spin.value()),
            "created_by": self._operator_name(),
            # 手工加的行一律算"套餐外"：不显式写这一项的话，数据库会按
            # "有打包价就当套餐内"兜底，加的项目会被套餐价吞掉、一分钱不收。
            "from_package": False,
        }

    def _line_owner(self, line):
        return (line.get("created_by") or self.entry_record_owner or "").strip()

    def _line_editable(self, row):
        """已有内容能否改动：完整编辑模式可以；追加模式下只能动自己录入的行。"""
        if not self.entry_locked:
            return True
        if not self.entry_can_append:
            return False
        line = self.entry_lines[row] if 0 <= row < len(self.entry_lines) else {}
        if line.get("id") is None:  # 本次会话新加的行
            return True
        return self._line_owner(line) == (self._operator_name() or "").strip()

    def _setup_package_completer(self):
        """套餐下拉改成"可输入检索"：直接打汉字或拼音首字母就能筛。

        检索串存在 UserRole+1 里（名称 + 拼音），显示仍是「名称（N 项）」。
        和单位补全不同，这里不需要事后还原：可编辑 QComboBox 的内部连接会把
        用户选中的那一行设为当前项，框里显示的自然是 DisplayRole。
        """
        self.package_combo.setEditable(True)
        self.package_combo.setInsertPolicy(QComboBox.NoInsert)
        line = self.package_combo.lineEdit()
        line.setPlaceholderText("输入汉字或拼音检索套餐…")
        line.setClearButtonEnabled(True)
        completer = QCompleter(self.package_combo.model(), self)
        completer.setCompletionRole(Qt.UserRole + 1)
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        completer.setFilterMode(Qt.MatchContains)
        completer.setCompletionMode(QCompleter.PopupCompletion)
        completer.setMaxVisibleItems(10)
        completer.activated[QModelIndex].connect(self._on_package_activated)
        self.package_combo.setCompleter(completer)
        self._package_completer = completer
        # 输入了筛选词但没选中任何一项就离开焦点：把框恢复成当前项，
        # 否则框里留着一串拼音，看起来像"选了某个不存在的套餐"。
        line.editingFinished.connect(self._settle_package_text)

    def _on_package_activated(self, index):
        """选中候选项后把下拉的当前项设成它。

        Qt 对可编辑 QComboBox 通常会自己设，但输入法/中文下偶发只改了文本、
        没改 currentIndex，导致"看着选了套餐，点套用没反应"。这里补一次，
        并在下一轮事件循环再补一次（补全写入不是同步完成的）。
        """
        if not index.isValid():
            return
        row = index.row()
        if 0 <= row < self.package_combo.count():
            self.package_combo.setCurrentIndex(row)
            QTimer.singleShot(0, lambda r=row: self.package_combo.setCurrentIndex(r))

    def _settle_package_text(self):
        """焦点离开时把输入框文字拉回当前选中项，清掉没选中的筛选词。"""
        if self.package_combo.currentIndex() < 0:
            self.package_combo.setCurrentIndex(0)

    def _sync_apply_package_button(self, *_args):
        """没选套餐时"套用"保持灰，避免点了没反应。"""
        if not hasattr(self, "apply_package_button"):
            return
        self.apply_package_button.setEnabled(bool(self.package_combo.currentData()))
        # 只有这一单还有打包价时才显示「取消套餐」
        if hasattr(self, "cancel_package_button"):
            self.cancel_package_button.setVisible(self.entry_charge_cents is not None)

    def _cancel_package(self):
        """手动取消套餐打包价。

        必须先说清代价：取消后实收会改成"各行实收之和"，和打包价往往差很多
        （健康证 80 元、明细合计 160 元，一点就翻倍）。导入进来的账也带着
        `charge_cents`（Excel 的「金额」列），按钮同样会亮——这类账其实没有
        "套餐"可取消，误点的后果和真套餐一样。
        """
        if self.entry_charge_cents is None:
            return
        before = int(self.entry_charge_cents)
        after = sum(line_charge_cents(line) for line in self.entry_lines)
        if after != before:
            answer = QMessageBox.question(
                self, "取消套餐打包价",
                f"取消后，这一单的实收将从 {money(before)} 改成按明细合计 {money(after)}。\n\n"
                f"（差额 {money(after - before)}）\n\n确定要取消吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        self.draft.clear_package()
        self.refresh_entry_table()
        self._sync_apply_package_button()
        self.statusBar().showMessage(
            f"已取消套餐打包价，这一单改按明细合计 {money(after)} 结算。", 6000)

    def _maybe_clear_package(self):
        """套餐项目被删光后，打包价必须一起失效。

        写库时 `Database._line_from_package` 保证"有打包价就有套餐行"，
        所以"有打包价却一行套餐内明细都不剩"只可能是用户把套餐项目删光了——
        这时还按打包价结算就是少收（80 元的单改成 200 元手加项目仍收 80）。
        """
        if self.entry_charge_cents is None:
            return False
        if self.draft.has_package_line():
            return False
        self.draft.clear_package()
        self.statusBar().showMessage(
            "套餐项目已全部删除，已取消套餐打包价，改按明细单价结算。", 8000)
        return True

    def _refresh_entry_packages(self, *_args):
        """刷新登记页的套餐下拉：只列启用中的套餐，并按「检索套餐」框过滤。

        过滤规则与明细区的「检索项目」一致：关键词包含匹配（汉字和拼音首字母都行），
        只留下匹配的套餐；命中后直接停在第一项，少点一次下拉。
        """
        if not hasattr(self, "package_combo"):
            return
        current = self.package_combo.currentData()
        keyword = (self.entry_package_search.text().strip().lower()
                   if hasattr(self, "entry_package_search") else "")
        packages = self.db.get_packages(include_disabled=False)
        if keyword:
            # search_text 返回「名称 + 拼音首字母」，所以 jkz / 健康 都能命中
            packages = [p for p in packages if keyword in search_text(p["name"])]
        placeholder = "没有匹配的套餐" if keyword and not packages else "选择套餐模板…"
        self.package_combo.blockSignals(True)
        self.package_combo.clear()
        self.package_combo.addItem(placeholder, None)
        self.package_combo.setItemData(0, "", Qt.UserRole + 1)   # 占位项不参与检索
        for package in packages:
            self.package_combo.addItem(
                f'{package["name"]}（{len(package["items"])} 项）', package["id"])
            # 检索串单独存一个角色：名称 + 拼音首字母，大小写不敏感
            self.package_combo.setItemData(
                self.package_combo.count() - 1,
                search_text(package["name"]), Qt.UserRole + 1)
        index = self.package_combo.findData(current)
        # 关键词命中时停在第一个匹配的套餐上（index 0 是占位项，等于"还没选"）
        if keyword and packages and index <= 0:
            index = 1
        self.package_combo.setCurrentIndex(max(0, index))
        self.package_combo.blockSignals(False)
        self._sync_apply_package_button()

    def apply_package(self):
        """把套餐展开成明细行：价格按当前价格表，数量用套餐里的设定。

        同项目允许不同价多行（彩超按部位），所以只有"项目+数量+单价+返款"
        完全一样的行才跳过，避免同一个套餐套两次把金额翻倍。
        """
        package_id = self.package_combo.currentData()
        if not package_id:
            QMessageBox.information(
                self, "未选择套餐模板",
                "请先在下拉框中选择需要套用的套餐模板，再执行套用操作。")
            return
        if self.entry_locked and not self.entry_can_append:
            QMessageBox.information(
                self, "操作受限", "该台账由其他人员录入，当前账户无修改权限。")
            return
        try:
            package = self.db.get_package(package_id)
        except ValueError as exc:
            QMessageBox.warning(self, "套餐不可用", str(exc))
            self._refresh_entry_packages()
            return
        catalogue = {item["code"]: item for item in self.db.get_items()}
        added, skipped, ignored = [], [], []
        for index, line in enumerate(package["items"], start=1):
            item = catalogue.get(line["code"])
            if item is None:
                ignored.append(f'{line["name"]}（项目已删除）')
                continue
            if not item["enabled"]:
                ignored.append(f'{item["name"]}（已停用）')
                continue
            quantity = int(line["quantity"] or item.get("default_quantity") or 1)
            price = (line["unit_price_cents"] if line["unit_price_cents"] is not None
                     else item["price_cents"])
            # 套餐里没预设折后就留 0，套用后由前台当场按这个人的折扣填。
            final = line.get("final_amount_cents") or 0
            candidate = {
                "code": item["code"], "quantity": quantity,
                "unit_price_cents": price, "final_amount_cents": final,
                "created_by": self._operator_name(),
                # 套餐带出来的行算在打包价里，事后手工加的不算（见 entry_charge_total_cents）。
                # 只有真带打包价的套餐才这么标：没定价的套餐，各项目本来就该按单价收。
                "from_package": package.get("charge_cents") is not None,
            }
            try:
                Database._check_line(item["code"], quantity, price, final,
                                     index, item["name"])
            except ValueError as exc:
                ignored.append(f'{item["name"]}：{exc}')
                continue
            if not self.draft.add(candidate):     # 重复行由 EntryDraft 拦下
                skipped.append(item["name"])
                continue
            added.append(item["name"])
        if added:
            # 套餐打包价：套用后这一单的真实金额就按套餐实收记，而不是各项单价合计。
            # 手工台账里收费总额与分项价格本来就常常对不上，导出「金额」列按这个值写。
            self.entry_charge_cents = package.get("charge_cents")
            self.entry_package_name = package["name"]
            self.refresh_entry_table()
        parts = [f'套餐「{package["name"]}」：新增 {len(added)} 项']
        if skipped:
            parts.append(f'跳过 {len(skipped)} 项（已存在相同数量和价格）')
        if ignored:
            parts.append(f'忽略 {len(ignored)} 项（{"；".join(ignored[:3])}）')
        message = "，".join(parts) + "。"
        self.statusBar().showMessage(message, 8000)
        if not added:
            QMessageBox.information(self, "无可添加项目", message)

    def add_entry_line(self):
        line = self._current_line()
        if not line["code"]:
            return
        if self.entry_locked and not self.entry_can_append:
            QMessageBox.information(
                self, "操作受限", "该台账由其他人员录入，当前账户无修改权限。")
            return
        # 判重口径只有一处：EntryDraft.same_line（含行实收）。
        # 界面以前另有一份四项版本，导致"同项目同数量同价、只有实收不同"的两行加不进去，
        # 而草稿层和补录路径都认它是两笔——同一件事两套判断，违反了 SOP 铁律 3。
        duplicate = next((x for x in self.entry_lines if EntryDraft.same_line(x, line)), None)
        if duplicate is not None:
            if self.entry_locked:
                owner = self._line_owner(duplicate) or "他人"
                QMessageBox.information(
                    self, "项目重复",
                    f'「{self.item_combo.currentText()}」已由 {owner} 按相同的数量与单价录入。\n'
                    f"如需调整数量，请联系 {owner} 或管理员。")
            else:
                QMessageBox.information(
                    self, "项目重复",
                    "明细表中已存在项目、数量、单价、折后金额与行实收完全相同的记录。\n"
                    "如需修改，请选中该行后编辑；若金额不同，请调整后再添加。")
            return
        if not self.item_enabled.get(line["code"], True):
            QMessageBox.information(
                self, "项目已停用",
                "该项目当前处于停用状态。如需继续使用，请在「价格与项目设置」中启用。")
            return
        self.draft.add(line)
        self.refresh_entry_table()
        self.entry_table.selectRow(len(self.entry_lines) - 1)

    def update_entry_line(self):
        row = self.entry_table.currentRow()
        if row < 0:
            QMessageBox.information(
                self, "未选择明细行", "请先在明细表中选择需要修改的项目行。")
            return
        if not self._line_editable(row):
            QMessageBox.information(
                self, "操作受限",
                "该明细行由其他人员录入，仅可修改本账户追加的项目。\n"
                "如需调整他人录入的明细，请联系原记账人或管理员。")
            return
        line = self._current_line()
        if any(i != row and EntryDraft.same_line(x, line)
               for i, x in enumerate(self.entry_lines)):
            QMessageBox.warning(
                self, "项目重复",
                "已存在项目、数量、单价、折后金额与行实收完全相同的明细行，"
                "无法保存为两行完全相同的记录。\n"
                "请调整数量或金额后重试。")
            return
        old_code = self.entry_lines[row]["code"]
        if not self.item_enabled.get(line["code"], True) and line["code"] != old_code:
            QMessageBox.information(
                self, "项目已停用",
                "该项目当前处于停用状态，无法作为替换项目使用。")
            return
        # 行 id、来源标记、原录入人由 EntryDraft.replace 统一保住：
        # 丢 id 会让保存多插一行，丢 from_package 会让套餐行被重复计价（80→174）。
        self.draft.replace(row, line)
        self.refresh_entry_table()
        self.entry_table.selectRow(row)

    def remove_entry_line(self):
        row = self.entry_table.currentRow()
        if row < 0:
            return
        if not self._line_editable(row):
            QMessageBox.information(
                self, "操作受限",
                "该明细行由其他人员录入，仅可删除本账户追加的项目。\n"
                "如需调整他人录入的明细，请联系原记账人或管理员。")
            return
        # 删掉"最后一行套餐内明细"会让打包价失效、实收跟着变——这和手动点
        # 「取消套餐」是同一件事，也该先把金额说清楚，不能只在状态栏闪一句。
        line = self.entry_lines[row]
        package_rows = [i for i, x in enumerate(self.entry_lines) if x.get("from_package")]
        if (self.entry_charge_cents is not None and line.get("from_package")
                and package_rows == [row]):
            before = int(self.entry_charge_cents)
            after = sum(line_charge_cents(x)
                        for i, x in enumerate(self.entry_lines) if i != row)
            if after != before:
                if len(self.entry_lines) == 1:
                    # 删完这一行页面就空了，说"按明细合计 0 元"容易被听成"变成免费单"
                    detail = (f"删掉这一行后这一单就没有项目了，打包价 {money(before)} "
                              f"会一起取消。保存前记得重新添加项目。")
                else:
                    detail = (f"删掉这一行后套餐里就没有项目了，打包价 {money(before)} 会一起取消，"
                              f"\n这一单改为按明细合计 {money(after)} 结算。")
                answer = QMessageBox.question(
                    self, "删掉最后一个套餐项目",
                    f"{detail}\n\n确定要删除吗？",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if answer != QMessageBox.Yes:
                    return
        self.draft.remove(row)          # 已入库的行自动记进待删列表
        self._maybe_clear_package()     # 套餐行删光了，打包价跟着失效
        self.refresh_entry_table()

    def load_selected_entry_line(self):
        row = self.entry_table.currentRow()
        if not 0 <= row < len(self.entry_lines):
            return
        line = self.entry_lines[row]
        # 程序化回填不是用户编辑：屏蔽信号，否则"点一下表格行"就会被标成已修改，
        # 触发自动保存，关闭窗口时还会追问要不要保存一条根本没改过的台账。
        dirty_before, timer_before = self.entry_dirty, self.autosave_timer.isActive()
        blockers = [QSignalBlocker(widget) for widget in
                    (self.item_combo, self.quantity_spin, self.price_spin,
                     self.charge_spin, self.final_spin)]
        try:
            self.item_combo.setCurrentIndex(self.item_combo.findData(line["code"]))
            self.quantity_spin.setValue(line["quantity"])
            self.price_spin.setValue(line["unit_price_cents"] / 100)
            # 这一行原本填的实收优先；没填过才按单价×数量回显。
            # 冲销账（导入的红冲/退货）实收与折后都是负数：限位 0 的控件会把它
            # 压成 0.00，前台看到的是"这单没收钱"，还会被误存成 0。
            # 所以按这一行的实际值放开下限——只有在回填已有负数时才会放开，
            # 新建行和普通行仍然是 0 起步、输不进负数。
            charge_yuan = line_charge_cents(line) / 100
            self.charge_spin.setMinimum(min(0.0, charge_yuan))
            self.charge_spin.setValue(charge_yuan)
            final_yuan = line_final_cents(line) / 100
            self.final_spin.setMinimum(min(0.0, final_yuan))
            self.final_spin.setValue(final_yuan)
        finally:
            del blockers  # 释放即恢复信号
        # 从已有行回填的实收算"人定的值"，之后改数量不该把它冲掉
        self._charge_manual = True
        self.update_line_preview()
        self.entry_dirty = dirty_before
        if not timer_before:
            self.autosave_timer.stop()

    def refresh_entry_table(self):
        self.entry_dirty = True
        self.entry_table.setRowCount(len(self.entry_lines))
        item_names = {x["code"]: x["name"] for x in self.db.get_items()}
        for row, line in enumerate(self.entry_lines):
            final = line_final_cents(line)
            if line.get("from_package"):
                charge_text = "套餐内"          # 这一项的钱已经含在套餐打包价里
            else:
                charge_text = money(line_charge_cents(line))
            values = (
                item_names.get(line["code"], "未知项目"), str(line["quantity"]),
                money(line["unit_price_cents"]), charge_text, money(final),
                self._line_owner(line) or "—",
            )
            editable = self._line_editable(row)
            for col, value in enumerate(values):
                # v2：金额与数量列用等宽字体右对齐，账本能竖着比大小
                if col in (1, 2, 4):
                    item = money_item(value, disabled=not editable)
                elif col == 3 and charge_text != "套餐内":
                    item = money_item(value, disabled=not editable)
                else:
                    item = QTableWidgetItem(value)
                if col == 4:
                    item.setTextAlignment(Qt.AlignCenter)
                if not editable:
                    item.setForeground(QColor(TEXT_DISABLED))
                    item.setToolTip("该明细行由他人录入，不可修改。")
                self.entry_table.setItem(row, col, item)
        # 合计条只放两个总数：套餐/加项的拆分写在悬停提示里，明细表的「实收」列
        # 也已经标了"套餐内"或具体金额，一句话塞不下反而会被截断。
        self.total_label.setText(
            f"实收 {money(self.entry_charge_total_cents())} ｜ 折后 {money(self.entry_total_cents())}")
        gross = self.entry_gross_cents()
        charge = self.entry_charge_total_cents()
        if self.entry_charge_cents is not None:
            extra = charge - int(self.entry_charge_cents)
            if extra > 0:
                self.total_label.setToolTip(
                    f"实收 = 套餐打包价 {money(int(self.entry_charge_cents))} + "
                    f"套餐外新增 {money(extra)}；各项单价合计 {money(gross)}。")
            else:
                self.total_label.setToolTip(
                    f"实收按套餐打包价 {money(int(self.entry_charge_cents))} 记；"
                    f"各项单价合计 {money(gross)}，导出「金额」列写实收金额。")
        else:
            self.total_label.setToolTip(
                "实收＝各行实收之和（行实收默认等于单价 × 数量，可单独改低）；"
                "套了打包价套餐时＝套餐价 + 套餐外各行实收。"
                "折后＝各行人工填写的诊断费/返款之和。")
        self._sync_line_buttons()
        self._schedule_autosave_if_ready()

    def entry_total_cents(self):
        """折后合计：各行给检查科室的诊断费/返款之和（人工填写，不派生）。"""
        return sum(line_final_cents(x) for x in self.entry_lines)

    def entry_gross_cents(self):
        """收费合计：这个人交了多少钱（单价 × 数量 求和），与导出表「金额」列同口径。"""
        return sum(
            int(x.get("unit_price_cents", 0)) * int(x["quantity"])
            for x in self.entry_lines
        )

    def entry_charge_total_cents(self):
        """这一单真实收的钱 = 套餐打包价 + 套餐之外手工加的项目。

        套了健康证（打包 80）之后又加一项化验（113），这一单就是 193：
        套餐里那几项已经算在 80 里了，不能再按单价重复加；
        但后加的项目本来就不在套餐内，该按单价收。
        没设打包价时，整个式子退化成"全部明细合计"。

        判断本身不写在这里：走 database.charge_from_lines，与查询页、统计页、
        导出、账目自检是同一个函数，避免"界面一个数、导出另一个数"。
        """
        return charge_from_lines(self.entry_charge_cents, self.entry_lines)

    def _entry_valid(self):
        return bool(
            self.channel_combo.currentData()
            and self.name_edit.text().strip()
            and self.entry_lines
        )

    def _schedule_autosave_if_ready(self):
        if self._entry_valid():
            self.autosave_timer.start()
        else:
            self.autosave_label.setText("自动保存：等待姓名和项目")

    def mark_entry_dirty(self, *_args):
        if self.entry_locked:
            return
        self.entry_dirty = True
        self._schedule_autosave_if_ready()

    def confirm_discard_entry(self):
        if not self.entry_dirty:
            return True
        answer = QMessageBox.question(
            self, "放弃未保存内容",
            "当前登记页存在尚未保存的录入内容。\n"
            "继续操作将放弃这些内容，且不可恢复。\n\n确定继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        return answer == QMessageBox.Yes

    def _set_entry_locked(self, locked, reason="", can_append=False):
        """打开他人录入的台账时的界面状态。

        locked=False：完整编辑（本人或管理员）。
        locked=True + can_append=True：追加模式——日期/类型/单位/姓名与已有明细行锁定，
        但可以新增项目行、改删自己追加的行（方案 B）。
        locked=True + can_append=False：纯只读（未登录等场景）。
        """
        self.entry_locked = locked
        self.entry_can_append = can_append
        compose = not locked or can_append  # 用于"拼一条新明细行"的控件
        for widget in (self.date_edit, self.channel_combo):
            widget.setEnabled(not locked)
        # 追加模式下必须保留"更新/移除"的可点状态：别人追加的项目归别人，
        # 一行一行判断归属（_sync_line_buttons），不能因为整条记录不是自己建的就锁死。
        for widget in (self.update_line_button, self.remove_line_button):
            widget.setEnabled(compose)
        for widget in (self.item_combo, self.quantity_spin, self.price_spin,
                       self.final_spin, self.add_line_button,
                       self.save_entry_button):
            widget.setEnabled(compose)
        self.unit_edit.setReadOnly(locked)
        self.name_edit.setReadOnly(locked)
        if locked:
            self.autosave_timer.stop()
            self.entry_dirty = False
            if can_append:
                self.autosave_label.setText("追加模式：可新增项目，但已录入的内容不可改")
                self.autosave_label.setToolTip(
                    f"{reason}\n你可以在下方添加新的体检项目；已有项目只能由原记账人或管理员修改。")
            else:
                self.autosave_label.setText("只读：无修改权限")
                self.autosave_label.setToolTip(reason)
        else:
            self.autosave_label.setToolTip("")
        self._sync_line_buttons()

    def _select_default_entry_line(self):
        """打开台账后默认选中「自己能动的那一行」。

        按钮的可用性跟着选中行走（见 _sync_line_buttons），若一行都不选，
        「更新/移除」自然是灰的——容易被当成"权限还是没放开"。所以进来就替
        用户选好：优先选自己录入的行，没有就选第一行（至少能看清归属）。
        """
        if not self.entry_lines:
            return
        target = next((i for i in range(len(self.entry_lines)) if self._line_editable(i)), 0)
        self.entry_table.selectRow(target)
        self._sync_line_buttons()

    def _sync_line_buttons(self):
        """「更新选中行 / 移除选中行」只在选中行确实归自己时才可点。

        归属按行判断而不是按记录判断：一条台账里可以有多个记账人追加的行，
        A 的行 A 能改删，B 追加的行 B 也能改删，管理员不受限。
        """
        if not hasattr(self, "entry_table") or not hasattr(self, "remove_line_button"):
            return
        row = self.entry_table.currentRow()
        has_line = 0 <= row < len(self.entry_lines)
        editable = has_line and self._line_editable(row)
        allow = editable and (not self.entry_locked or self.entry_can_append)
        if not has_line:
            tip = "请先在下方表格选中一行。"
        elif not editable:
            owner = self._line_owner(self.entry_lines[row]) or "他人"
            tip = f"该行由 {owner} 录入，你只能改删自己追加的项目。"
        else:
            tip = ""
        for button in (self.update_line_button, self.remove_line_button):
            button.setEnabled(allow)
            button.setToolTip(tip)

    def _entry_permission(self, record_id):
        """当前用户对某条记录是否可编辑 + 原因。"""
        return self.db.can_edit_record(record_id, self.current_user)

    def confirm_new_record(self):
        if self.confirm_discard_entry():
            self.new_record()

    def new_record(self):
        self.autosave_timer.stop()
        self._set_entry_locked(False)
        self.draft.reset()          # 记录 id、明细、打包价、待删列表一次清干净
        self.original_channel = None
        self.entry_record_owner = ""
        self.dup_declined_key = None
        self.entry_title.setText("新增台账")
        self.date_edit.setDate(QDate.currentDate())
        first_enabled = self._first_enabled_channel()
        if first_enabled:
            self.channel_combo.setCurrentIndex(self.channel_combo.findData(first_enabled))
        self.unit_edit.clear()
        self.name_edit.clear()
        # 套餐回到"未选择"：上一笔套用过的套餐不能带着进入下一笔，
        # 否则前台一路点保存会把同一个套餐反复套到别人账上。
        if getattr(self, "package_combo", None) is not None:
            self.package_combo.setCurrentIndex(0)
        self.item_combo.setCurrentIndex(0)
        self.quantity_spin.setValue(1)
        # 上一笔若是冲销账，实收/折后下限被放开过负数，这里必须复位
        self._reset_charge_limits()
        self.on_entry_item_changed()
        self.refresh_entry_table()
        self._refresh_entry_item_prices()
        self.entry_dirty = False
        self.autosave_timer.stop()
        self.autosave_label.setText("自动保存：输入完整后自动保存")
        self.name_edit.setFocus()

    # ---------- 一单状态的代理：真实值都在 self.draft，避免出现两份状态 ----------

    @property
    def current_record_id(self):
        return self.draft.record_id

    @current_record_id.setter
    def current_record_id(self, value):
        self.draft.record_id = value

    @property
    def entry_is_new_session(self):
        return self.draft.is_new_session

    @entry_is_new_session.setter
    def entry_is_new_session(self, value):
        self.draft.is_new_session = value

    @property
    def entry_lines(self):
        return self.draft.lines

    @entry_lines.setter
    def entry_lines(self, value):
        # 保留写入入口是为了测试和少量整体替换；日常增删改请用 self.draft 的方法，
        # 那样才会自动维护行 id 与 from_package。
        self.draft.lines = value

    @property
    def entry_charge_cents(self):
        return self.draft.charge_cents

    @entry_charge_cents.setter
    def entry_charge_cents(self, value):
        self.draft.charge_cents = value

    @property
    def entry_package_name(self):
        return self.draft.package_name

    @entry_package_name.setter
    def entry_package_name(self, value):
        self.draft.package_name = value

    @property
    def entry_deleted_ids(self):
        return self.draft.deleted_ids

    @entry_deleted_ids.setter
    def entry_deleted_ids(self, value):
        self.draft.deleted_ids = value

    def _setup_unit_completer(self):
        """单位名自动补全：候选取自历史录入值，按使用频次排序。

        用 MatchContains 而不是默认的 StartsWith——手工台账里同一单位常有
        "XX公司""XX公司（入职）"这类前后缀差异，只匹配首字会漏掉大半；
        录入人也常只记得名称中间的几个字。
        """
        completer = QCompleter(self)
        completer.setModel(UnitListModel([], self))
        # 用 EditRole（名称+拼音首字母）匹配、DisplayRole（纯名称）显示，
        # 这样汉字和字母可以共用一套过滤规则
        completer.setCompletionRole(Qt.EditRole)
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        completer.setFilterMode(Qt.MatchContains)
        completer.setCompletionMode(QCompleter.PopupCompletion)
        completer.setMaxVisibleItems(8)
        # 弹窗是独立顶层窗口，吃不到主窗口的 QSS，必须单独上色；
        # 加 FramelessWindowHint 才能让 border-radius 在顶层窗口上生效
        popup = completer.popup()
        popup.setWindowFlags(popup.windowFlags() | Qt.FramelessWindowHint)
        popup.setStyleSheet(POPUP_QSS)
        self.unit_edit.setCompleter(completer)
        # 两条都要连：QCompleter 选中后，QLineEdit 会自己把 completionRole 的内容
        # 写进输入框，而这次写入发生在 activated 之后（顺序不受我们控制）。只连
        # activated[str] 时，实测结果是"自来水公司 zlsgs"——我们还原完又被覆盖回去。
        # 所以再用索引重载 + 事件循环下一轮兜底，保证最终落进框里的是纯单位名。
        completer.activated[QModelIndex].connect(self._apply_unit_index)
        completer.activated[str].connect(self._apply_unit_completion)
        self._unit_completer = completer
        self._refresh_unit_candidates()

    def _apply_unit_index(self, index):
        """选中候选（索引重载）：取显示值，也就是纯单位名。"""
        if not index.isValid():
            return
        name = index.data(Qt.DisplayRole)
        if name:
            self._set_unit_name(str(name))

    def _set_unit_name(self, name):
        """写入单位名，并等这一轮事件处理完再校正一次。

        QLineEdit 的补全写入不是同步完成的，会被我们在 activated 里做的
        setText 抢在前面。下一轮事件循环里如果发现文本还带着拼音尾巴
        （以单位名开头但更长），再擦一次；用户已经重新输入别的字则不动。
        """
        self.unit_edit.setText(name)

        def settle():
            current = self.unit_edit.text()
            if current != name and current.startswith(name):
                self.unit_edit.setText(name)

        QTimer.singleShot(0, settle)

    def _apply_unit_completion(self, text):
        """选中候选后把输入框改回纯单位名。

        QCompleter 插入的是 completionRole 的内容，而那个角色存的是
        「名称 + 拼音首字母」的检索串，直接落进输入框会多出一串字母。
        """
        if not text:
            return
        completer = getattr(self, "_unit_completer", None)
        model = completer.model() if completer is not None else None
        name = model.nameForSearch(text) if isinstance(model, UnitListModel) else text
        if name != text:
            self._set_unit_name(name)

    def _refresh_unit_candidates(self):
        """重取候选。单位集合只在保存后才会变，不必每次按键查库。"""
        completer = getattr(self, "_unit_completer", None)
        if completer is None:
            return
        model = completer.model()
        if isinstance(model, UnitListModel):
            model.setUnits(self.db.get_unit_candidates())

    def _autosave_timeout(self):
        if not self._entry_valid():
            self.autosave_label.setText("自动保存：等待姓名和项目")
            return
        # 自动保存是后台行为：遇到同日同客户只提示、不弹窗。
        # 弹窗会抢在前台改日期/改名之前跳出来（500ms 防抖），而且会打断录入。
        self._save_record_now(interactive=False)

    def manual_save_record(self):
        if not self._entry_valid():
            self.autosave_label.setText("自动保存：等待姓名和项目")
            self.statusBar().showMessage("请至少填写姓名并添加一个项目，填写完整后会自动保存。", 5000)
            return
        # 手动点保存 = 明确想存：清掉上一次"取消"留下的抑制，重新问一次查重
        self.dup_declined_key = None
        # 不能用 current_record_id 是否为 None 判断：录入时自动保存早就把它填上了，
        # 用户点「立即保存」时若按「修改已有记录」处理，就不会弹提示、也不会清空，
        # 前台会以为保存没生效。本次会话从空页新录的一笔一律算「新建」。
        was_new = self.current_record_id is None or self.entry_is_new_session
        result = self._save_record_now()
        if result == SAVE_OK and was_new:
            # 新建保存成功 → 清空并进入下一笔，不需要再点「清空 / 新建」。
            # 必须用保存前的 was_new 判断：保存后 current_record_id 已经有值，
            # 而"修改已有记录"点保存不能清空，否则用户一改就找不到刚才那条。
            saved_id = self.current_record_id
            self.new_record()
            info(self, "保存成功", f"台账 #{saved_id} 已保存，可以录下一笔了。")

    def _save_record_now(self, interactive=True, allow_loss=False):
        """保存当前登记页，返回三态之一（见 SAVE_OK / SAVE_FAIL / SAVE_CANCEL）。

        区分"失败"和"用户主动取消"很关键：失败要提示检查数据，取消是用户自己
        决定不存，提示语和后续处理都不同——尤其是关闭窗口时，取消应该问
        "放弃这些修改吗"，而不是把人锁在窗口里。
        """
        if self.entry_locked and not self.entry_can_append:
            self.statusBar().showMessage("该台账由他人录入，你没有修改权限。", 5000)
            return SAVE_FAIL
        channel = self.channel_combo.currentData()
        if not channel:
            self.autosave_label.setText("自动保存：等待台账类型")
            return SAVE_FAIL
        is_new = self.current_record_id is None
        if not is_new and self.entry_locked:
            return SAVE_OK if self._save_appended_lines(interactive=interactive) else SAVE_FAIL
        record_date = self.date_edit.date().toString("yyyy-MM-dd")
        # 兜底：任何路径（直接改列表、以后新增的操作）漏清了套餐价，
        # 这里在写库前再对一次，避免"套餐项目没了还按打包价收钱"。
        if self._maybe_clear_package():
            self.update_line_preview()
        # 返款（折后合计）不能大于实收 —— 比实收多就是赔钱
        if not allow_loss:
            decision = self._confirm_loss_if_any(interactive)
            if decision == "cancel":
                self.autosave_label.setText("自动保存：金额校验未通过，未保存")
                return SAVE_CANCEL
            if decision == "defer":
                return SAVE_FAIL
            if decision == "allow":
                allow_loss = True
        if is_new and not self.channel_enabled.get(channel, True):
            self.autosave_label.setText("自动保存：台账类型已停用")
            self.statusBar().showMessage("该台账类型已停用，请先在“价格与项目设置”中启用。", 5000)
            return SAVE_FAIL
        if not is_new and channel != self.original_channel and not self.channel_enabled.get(channel, True):
            self.autosave_label.setText("自动保存：台账类型已停用")
            self.statusBar().showMessage("不能将记录改为已停用的台账类型。", 5000)
            return SAVE_FAIL
        record_date = self.date_edit.date().toString("yyyy-MM-dd")
        if is_new:
            handled = self._handle_duplicate_customer(
                record_date, self.unit_edit.text(), self.name_edit.text(),
                interactive=interactive)
            if handled == "append":
                return SAVE_OK
            if handled == "cancel":
                return SAVE_CANCEL
            if handled == "defer":
                return SAVE_FAIL
        args = (record_date, channel, self.unit_edit.text(), self.name_edit.text(), self.entry_lines,
                self._operator_name())
        try:
            if is_new:
                self.current_record_id = self.db.create_record(
                    *args, charge_cents=self.entry_charge_cents,
                    package_name=self.entry_package_name, allow_loss=allow_loss)
                self._sync_entry_line_ids()
                self.entry_title.setText(f'自动保存  #{self.current_record_id}')
            else:
                self.db.update_record(self.current_record_id, *args, actor=self.current_user,
                                      deleted_ids=list(self.entry_deleted_ids),
                                      charge_cents=self.entry_charge_cents,
                                      package_name=self.entry_package_name,
                                      allow_loss=allow_loss)
                # 编辑已存在的账时新加的行，同样要把库里的行 id 回填到界面。
                # 漏了这一步，用户多点几次「立即保存」就会多插几行（实测点 3 次涨 3 行）。
                self._sync_entry_line_ids()
            self.draft.clear_deleted()
            self.original_channel = channel
            self.entry_dirty = False
            self.entry_last_error = ""
            saved_at = datetime.now().strftime("%H:%M:%S")
            self.autosave_label.setText(f"自动保存：{saved_at} 已保存")
            self.statusBar().showMessage(f"台账 #{self.current_record_id} 已自动保存。", 4000)
            self.refresh_records()
            self._refresh_unit_candidates()
            return SAVE_OK
        except LossError as exc:
            # 前置预检漏掉的情况（例如库里还有界面没载入的行）：这里不静默失败
            self.autosave_label.setText("自动保存：金额校验未通过，未保存")
            self.statusBar().showMessage(str(exc), 12000)
            return SAVE_FAIL
        except PermissionError as exc:
            self._set_entry_locked(True, str(exc))
            self.statusBar().showMessage(str(exc), 8000)
            return SAVE_FAIL
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.autosave_label.setText("自动保存：失败，请检查数据")
            self.statusBar().showMessage(f"自动保存失败：{exc}", 8000)
            self.entry_last_error = str(exc)
            return SAVE_FAIL

    def _entry_loss_cents(self):
        """这一单会亏多少（分）：折后合计 - 实收。正数才是亏。"""
        return self.draft.total_final() - self.entry_charge_total_cents()

    def _confirm_loss_if_any(self, interactive=True):
        """返款大于实收时先拦一次。

        返款是给检查科室的诊断费，比实收多就是这一单在赔钱——多半是折后金额
        填多了一位，或者实收漏收。自动保存只提示、不弹窗（弹窗会打断录入）。

        Returns:
            "ok"     不亏，照常保存
            "allow"  确认要保存（历史账或真的亏本做活动）
            "cancel" 用户选了"返回修改"
            "defer"  自动保存遇到亏损，先不写库
        """
        gap = self._entry_loss_cents()
        if gap <= 0:
            return "ok"
        total_final = self.draft.total_final()
        charge = self.entry_charge_total_cents()
        if not interactive:
            self.autosave_label.setText("自动保存：金额校验未通过，未保存")
            # 历史账（导入的、折后本来就大于实收）打开后只改个姓名，自动保存会一直不写库。
            # 必须说清"怎么才能存上"，否则用户以为已经存好了。
            self.statusBar().showMessage(
                f"金额校验未通过：返款 {total_final / 100:,.2f} 元 高于 实收 "
                f"{charge / 100:,.2f} 元，差额 {gap / 100:,.2f} 元。"
                f"请调整「折后金额」；如确认按当前金额保存，点「立即保存」确认后写入。", 15000)
            return "defer"
        # 用实例而不是静态方法：QMessageBox.question 的正文宽度不由调用方控制，
        # 长文案会被压到 200px 左右、每行折成几个字，读起来很费劲。
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("金额校验未通过")
        box.setText(
            "本单返款金额高于实收金额，入账逻辑存在矛盾。\n\n"
            f"　　返款 {total_final / 100:,.2f} 元\n"
            f"　　实收 {charge / 100:,.2f} 元\n"
            f"　　差额 {gap / 100:,.2f} 元\n\n"
            "返款为支付给检查科室的诊断费用，\n"
            "正常应低于实收金额。\n"
            "请核对各明细行的「折后金额」是否录入有误，\n"
            "或本单实收是否存在漏收。\n\n"
            "如确认按当前金额保存，请选择「确认」。")
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        # 只约束这个对话框的正文宽度：QMessageBox 默认按最窄文本排版
        box.setStyleSheet("QLabel#qt_msgbox_label { min-width: 380px; }")
        answer = box.exec()
        return "allow" if answer == QMessageBox.Yes else "cancel"

    def _sync_entry_line_ids(self):
        """保存后把库里的行 id 回填到界面行上。新建和编辑分支都要调。

        不回填的后果：下一轮保存会把同样的行当成"新增"再插一遍——用户双击
        一条账、加个项目、连点几次「立即保存」，账目就多出几行。

        匹配规则在 EntryDraft.mark_saved 里：按「项目+数量+单价+折后+实收」配，
        不按位置（库里按 id 排、界面按录入顺序，位置经常对不上）。
        """
        if self.current_record_id is None:
            return
        try:
            items = self.db.get_record(self.current_record_id)["items"]
        except (ValueError, sqlite3.Error):
            return
        self.draft.mark_saved(items)

    def _handle_duplicate_customer(self, record_date, unit, name, interactive=True):
        """新建台账前命中同客户（同日 + 同单位 + 同姓名）时处理。

        只匹配**同一天**的账：`find_similar_records` 用 record_date 精确比对，
        昨天/前天的同名同单位记录不会命中。

        返回 "new"（继续新建）/ "append"（改为补录到已有记录）/
        "cancel"（本次不保存）/ "defer"（自动保存遇到同客户，先不写库）。
        """
        if not self.current_user:
            return "new"
        key = (record_date, (unit or "").strip(), (name or "").strip())
        if key == self.dup_declined_key:
            return "cancel"
        matches = self.db.find_similar_records(record_date, unit, name)
        if not matches:
            return "new"
        if not interactive:
            # 自动保存遇到同客户：不弹窗、也不静默新建（否则用户点「立即保存」时
            # 已经不算新建，就再也不会问"新建还是补录"了）。停在这里等人工确认。
            self.autosave_label.setText("自动保存：同日同客户已有账，请点「立即保存」确认")
            self.statusBar().showMessage(
                f"{record_date} 这天「{unit or '未填单位'} / {name}」已有 {len(matches)} 条账，"
                "点「立即保存」可选择补录或另开一条。", 10000)
            return "defer"
        dialog = DuplicateCustomerDialog(matches, self)
        dialog.exec()
        if dialog.choice == "append":
            # 只把「还没入库的新行」带过去。带 id 的行表示它已经是库里某行明细，
            # 多半是上一条记录（甚至刚删掉那条）残留在页面上的——跟着搬进目标
            # 台账就会变成"重新登记却带出旧项目"。
            pending = [dict(line) for line in self.entry_lines if line.get("id") is None]
            if not pending:
                QMessageBox.information(
                    self, "无可补录项目",
                    "当前页面没有新增的项目明细。\n"
                    "如需修改该条台账，请在「记录查询」中双击打开。")
                return "cancel"
            if not self._open_record(dialog.target_id, pending_lines=pending):
                return "cancel"
            # _open_record 会停掉自动保存定时器：这里必须立即写库，
            # 否则追加行只停在界面上，一旦异常退出就丢了。
            return "append" if self._save_record_now() == SAVE_OK else "cancel"
        if dialog.choice == "cancel":
            # 记下这个键，避免自动保存定时器每次都弹同一个窗；
            # 但只抑制"自动保存"，手动保存和关闭窗口仍会重新询问。
            self.dup_declined_key = key
            self.autosave_timer.stop()
            self.statusBar().showMessage("已取消保存：未写入任何数据。", 6000)
            return "cancel"
        self.dup_declined_key = None
        return "new"

    def _save_appended_lines(self, interactive=True, allow_loss=False):
        """追加模式保存：只写新增行 + 本人行的改动/删除。

        返款不能大于实收这条同样要守——补录时加项目、加折后，一样可能把这单做成亏的。
        """
        if not allow_loss:
            decision = self._confirm_loss_if_any(interactive)
            if decision in ("cancel", "defer"):
                return False
            allow_loss = decision == "allow"
        my_name = (self._operator_name() or "").strip()
        new_items = []
        updated_items = []
        for line in self.entry_lines:
            if line.get("id") is None:
                new_items.append(line)
            elif self._line_owner(line) == my_name:
                updated_items.append({
                    "id": line["id"], "code": line["code"], "quantity": line["quantity"],
                    "unit_price_cents": line["unit_price_cents"],
                    "final_amount_cents": line_final_cents(line),
                    # 行实收与套餐标记必须带上：漏了这两项，补录时把实收改低
                    # 保存后库里还是旧值，钱一分没变且不报错。
                    "charge_cents": line.get("charge_cents"),
                    "from_package": bool(line.get("from_package")),
                })
        if not new_items and not updated_items and not self.entry_deleted_ids:
            self.entry_dirty = False
            return True
        try:
            self.db.append_record_items(
                self.current_record_id, new_items=new_items, updated_items=updated_items,
                deleted_ids=list(self.entry_deleted_ids), actor=self.current_user,
                allow_loss=allow_loss,
            )
        except LossError as exc:
            self.autosave_label.setText("自动保存：金额校验未通过，未保存")
            self.statusBar().showMessage(str(exc), 12000)
            return False
        except PermissionError as exc:
            QMessageBox.warning(self, "保存未完成", str(exc))
            self._reload_current_record()
            return False
        except (ValueError, sqlite3.Error) as exc:
            self.autosave_label.setText("自动保存：失败，请检查数据")
            self.statusBar().showMessage(f"追加保存失败：{exc}", 8000)
            return False
        self.draft.clear_deleted()
        self.entry_dirty = False
        saved_at = datetime.now().strftime("%H:%M:%S")
        self.autosave_label.setText(f"自动保存：{saved_at} 已保存")
        self.statusBar().showMessage(
            f"已向台账 #{self.current_record_id} 追加 {len(new_items)} 个项目。", 6000)
        self._reload_current_record()
        return True

    def _reload_current_record(self):
        record_id = self.current_record_id
        if record_id is None:
            return
        self._open_record(record_id)
        self.nav.setCurrentIndex(0)

    def _open_record(self, record_id, pending_lines=None):
        """把某条记录载入登记页（可选带上待追加的新行），并按权限设置编辑/追加模式。"""
        try:
            record = self.db.get_record(record_id)
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "无法打开台账", str(exc))
            return False
        # 一次性接住记录 id、明细行、打包价、套餐名，并清空待删列表；
        # 载入的是已有台账，entry_is_new_session 会被置为 False（保存时不清空页面）
        self.draft.load(record)
        self.original_channel = record["channel"]
        self.entry_record_owner = record["created_by"] or ""
        self.date_edit.setDate(QDate.fromString(record["record_date"], "yyyy-MM-dd"))
        self.channel_combo.setCurrentIndex(self.channel_combo.findData(record["channel"]))
        self.unit_edit.setText(record["unit"])
        self.name_edit.setText(record["name"])
        if pending_lines:
            # 去重按「项目 + 数量 + 单价 + 折后 + 实收」整行比对，不再只比项目代码：
            # 本软件本身就允许同一项目多行（彩超按部位、化验按组套，价格不同），
            # 只比代码会把「彩超（腹部）」当成「彩超（甲状腺）」已存在而丢掉一行。
            carried, skipped = [], []
            for line in pending_lines:
                if any(EntryDraft.same_line(line, existing) for existing in self.entry_lines):
                    skipped.append(line)
                else:
                    carried.append(line)
            # 待追加的行一律按新行处理：清掉原记录的行 id 和套餐标记
            # （带 id 会被认成已有明细、带套餐标记会被目标记录的打包价吞掉）
            self.draft.extend_pending(carried)
            for line in self.entry_lines:
                line.setdefault("created_by", self._operator_name())
            if skipped:
                QMessageBox.information(
                    self, "项目重复",
                    f"{len(skipped)} 个项目在该台账中已存在相同明细，未重复追加。\n"
                    "如需增加数量，请联系原记账人或管理员。")
        self.refresh_entry_table()
        # 历史台账里可能包含已停用项目，临时放行以便查看和追加
        self._refresh_entry_item_prices(extra_codes=[line["item_code"] for line in record["items"]])
        self.entry_dirty = bool(pending_lines)
        self.autosave_timer.stop()
        allowed, reason = self._entry_permission(record_id)
        others = sorted({
            self._line_owner(line) for line in self.entry_lines
            if line.get("id") is not None and self._line_owner(line)
            and self._line_owner(line) != self.entry_record_owner
        })
        if allowed:
            self._set_entry_locked(False)
            pending_tag = "　⚠ 待查" if record.get("check_status") == "pending" else ""
            self.entry_title.setText(f"修改台账  #{record_id}{pending_tag}")
            self.autosave_label.setText(
                "自动保存：本条金额待查，改完请到统计页「待查核对」确认"
                if record.get("check_status") == "pending" else "自动保存：修改后自动保存")
        else:
            can_append = bool(self.current_user)
            self._set_entry_locked(True, reason, can_append=can_append)
            owner = self.entry_record_owner or "他人"
            self.entry_title.setText(f"补录台账  #{record_id}（原记账人 {owner}）" if can_append
                                     else f"查看台账  #{record_id}（由 {owner} 录入，只读）")
            self.statusBar().showMessage(
                f'{reason}你可以在下方追加新的体检项目。' if can_append else reason, 6000)
        if others:
            self.statusBar().showMessage(
                f'注意：本条台账中有项目由 {"、".join(others)} 追加录入。', 6000)
        self._select_default_entry_line()
        self.nav.setCurrentIndex(0)
        return True

    def closeEvent(self, event):
        self.autosave_timer.stop()
        if self.entry_dirty and self._entry_valid():
            result = self._save_record_now()
            if result == SAVE_CANCEL:
                # 用户自己点了"取消保存"：不能当成失败把人锁在窗口里，
                # 但也不能默默把未保存的内容丢弃——问一次再走。
                answer = QMessageBox.question(
                    self, "放弃未保存的修改",
                    "当前登记页存在尚未保存的修改。\n"
                    "关闭窗口将放弃这些修改，且不可恢复。\n\n确定关闭吗？",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    event.ignore()
                    return
            elif result != SAVE_OK:
                detail = getattr(self, "entry_last_error", "") or "请检查数据或磁盘状态。"
                QMessageBox.warning(
                    self, "保存未完成",
                    f"关闭前自动保存未成功：{detail}\n\n"
                    "本次修改尚未写入数据库。请先处理上述问题，再关闭窗口。",
                )
                event.ignore()
                return
        event.accept()

    def _query_filters(self):
        # 先 interpretText：用户可能在日期框里刚敲完数字、光标还停在那一段上就点
        # 了「查询」，此时 date() 有可能还是旧值，而框里显示的已经是新日期。
        # 结果是"看着查 5 号，实际按 4 号或全部查"。强制让控件把文本落成值。
        self.query_start.interpretText()
        self.query_end.interpretText()
        return {
            "keyword": self.keyword_edit.text(),
            "channel": self.query_channel.currentData() or "",
            "start_date": self.query_start.date().toString("yyyy-MM-dd"),
            "end_date": self.query_end.date().toString("yyyy-MM-dd"),
        }

    def refresh_records(self):
        records = self.db.list_records(**self._query_filters())
        self.query_table.setRowCount(len(records))
        me = self.current_user or {}
        my_name = (me.get("name") or "").strip()
        i_am_admin = bool(me.get("is_admin"))
        appended_map = self.db.foreign_appended_counts()
        real_total = 0
        for row, record in enumerate(records):
            creator = (record["created_by"] or "").strip()
            editor = (record["updated_by"] or "").strip()
            # 精确到分钟即可：带秒的那一长串会把「单位 / 套餐」列挤到显示不下
            updated_at = record["updated_at"].replace("T", " ")[:16]
            # 修改人与记账人相同时不重复写名字（记账人已有单独一列）
            if editor and editor == creator:
                editor = ""
            editable = i_am_admin or not creator or creator == my_name
            foreign = appended_map.get(record["id"], 0)
            # 实收由 SQL 一处算好：套餐价 + 套餐外手工加的项目（与导出「金额」列同口径）
            real_cents = int(record["real_cents"] or 0)
            real_total += real_cents
            # 单位列：单位优先，没有就显示这一步套的套餐名，两者都有时并列
            unit_text = (record["unit"] or "").strip()
            package_text = (record["package_name"] or "").strip()
            # 套餐名自己常带括号（"健康证（食品）"），再用括号包一层就成了
            # "自来水公司（健康证（食品））"，又长又难读。改用间隔号分隔。
            if unit_text and package_text:
                unit_display = f"{unit_text} · {package_text}"
            else:
                unit_display = unit_text or package_text or "—"
            values = (
                # 编号是"本次筛选结果里的第几条"，不是数据库 id：
                # 选某一天时从 1 开始，选一段日期时按时间从远到近往下编。
                str(row + 1), record["record_date"], record["channel"], unit_display,
                record["name"], f'{record["item_count"]}（+{foreign}）' if foreign
                else str(record["item_count"]),
                money(real_cents), money(record["total_cents"]),
                creator or "—", f'{editor} {updated_at}' if editor else updated_at,
            )
            for col, value in enumerate(values):
                item = money_item(value, disabled=not editable) if col in (6, 7) else QTableWidgetItem(value)
                item.setData(Qt.UserRole, record["id"])
                if col in (0, 1, 2, 4, 5, 8):
                    item.setTextAlignment(Qt.AlignCenter)
                if not editable:
                    item.setToolTip(f'该台账由 {creator} 录入，只有本人或管理员可以修改。')
                    item.setForeground(QColor(TEXT_DISABLED))
                elif foreign and col == 5:
                    item.setToolTip(f'其中 {foreign} 个项目由他人追加录入。')
                self.query_table.setItem(row, col, item)
        self.query_summary.setText(
            f"共 {len(records)} 条，实收合计 {money(real_total)}"
            f" ｜ 折后合计 {money(sum(x['total_cents'] for x in records))}")
        if hasattr(self, "stats_item_table"):
            self.refresh_stats()

    def apply_stats_range(self, days):
        today = QDate.currentDate()
        if days == "today":
            # 只看今天：前台每天下班前用这一档对当天的账，比"本月"更常用
            self.stats_start.setDate(today)
            self.stats_end.setDate(today)
        elif days == 0:
            self.stats_start.setDate(QDate(1900, 1, 1))
            self.stats_end.setDate(QDate(9999, 12, 31))
        elif days is None:
            self.stats_start.setDate(QDate(today.year(), today.month(), 1))
            self.stats_end.setDate(QDate(today.year(), today.month(), today.daysInMonth()))
        elif days == "last":
            first = QDate(today.year(), today.month(), 1).addMonths(-1)
            self.stats_start.setDate(first)
            self.stats_end.setDate(QDate(first.year(), first.month(), first.daysInMonth()))
        else:
            self.stats_start.setDate(today.addDays(-(days - 1)))
            self.stats_end.setDate(today)
        self.refresh_stats()

    def _stats_range(self):
        # 同 _query_filters：先把框里的文本落成值，避免"显示 5 号、按 4 号算"
        self.stats_start.interpretText()
        self.stats_end.interpretText()
        return (
            self.stats_start.date().toString("yyyy-MM-dd"),
            self.stats_end.date().toString("yyyy-MM-dd"),
            self.stats_channel.currentData() or "",
        )

    def refresh_stats(self):
        """统计页两张表：实收只到「整单 / 按月」两层，项目层不摊实收。

        以前为了让三张表加总相等，把整单实收按标价占比分摊到项目行，摊出来的是
        "化验 77.94"这种不是任何真实收入的数字（套餐就是一单 80，没有哪项收了
        77.94），前台看不懂也对不了账。现在：

          · 顶部合计、按月汇总 —— 整单实收，真实收入；
          · 各项目汇总 —— 笔数 / 数量 / 折后，只回答"哪些项目做得多"。
        """
        start, end, channel = self._stats_range()
        data = self.db.stats_charge_overview(start, end, channel)
        rows = data["items"]
        months = data["months"]
        totals = data["totals"]

        self.stats_item_table.blockSignals(True)
        self.stats_item_table.setRowCount(len(rows))
        for row, item_data in enumerate(rows):
            values = (
                item_data["item_name"], str(item_data["record_count"]),
                str(item_data["total_quantity"]), money(item_data["final_cents"]),
            )
            for col, value in enumerate(values):
                cell = money_item(value) if col == 3 else QTableWidgetItem(value)
                if col in (1, 2):
                    cell.setTextAlignment(Qt.AlignCenter)
                self.stats_item_table.setItem(row, col, cell)
        self.stats_item_table.blockSignals(False)
        self.stats_item_total.setText(
            f'合计 {totals["record_count"]} 笔 ｜ 折后 {money(totals["final_cents"])}')

        self.stats_month_table.setRowCount(len(months))
        for row, month_data in enumerate(months):
            values = (
                month_data["month"], str(month_data["record_count"]),
                money(month_data["charge_cents"]), money(month_data["final_cents"]),
            )
            for col, value in enumerate(values):
                cell = money_item(value) if col in (2, 3) else QTableWidgetItem(value)
                if col == 1:
                    cell.setTextAlignment(Qt.AlignCenter)
                self.stats_month_table.setItem(row, col, cell)

        self.stats_summary.setText(
            f'共 {totals["record_count"]} 笔  ·  实收合计 {money(totals["charge_cents"])}'
            f'  ·  折后合计 {money(totals["final_cents"])}'
        )

    def verify_books(self):
        """账目自检：按记账人核对这段时间的账，只统计实收金额。

        以前这里弹的是一串口径结论（账面合计 / 明细合计 / 返款合计 …），
        前台既看不懂也不需要知道"返款"那条线。现在改成选一个记账人，
        直接列出他在这个区间记的全部账目和实收合计。
        """
        start, end, channel = self._stats_range()
        AuditByOperatorDialog(self.db, start, end, channel, self).exec()

    def open_pending_records(self):
        """列出本区间内金额可疑、尚未核对的记录，供人工逐笔确认。"""
        start, end, channel = self._stats_range()
        PendingRecordsDialog(self.db, self.current_user, start, end, channel, self).exec()
        self.refresh_stats()

    def export_stats(self):
        # openpyxl 导入要 1.8 秒，只在真导出时付这个成本，别拖慢每次启动
        from .exporter import export_stats_excel

        start, end, channel = self._stats_range()
        default = str(Path.home() / "Documents" / f"统计_{start}_{end}.xlsx")
        destination, _selected = QFileDialog.getSaveFileName(
            self, "导出统计结果", default, "Excel 文件 (*.xlsx)",
        )
        if not destination:
            return
        try:
            count = export_stats_excel(self.db, destination, start, end, channel)
            self.statusBar().showMessage(f"统计已导出：{destination}", 6000)
            QMessageBox.information(
                self, "导出完成",
                f"已导出 {count} 个项目的统计数据。\n\n文件位置：{destination}")
        except (ValueError, OSError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "导出未完成", str(exc))

    def reset_query(self):
        self.keyword_edit.clear()
        self.query_channel.setCurrentIndex(0)
        self.query_start.setDate(QDate(1900, 1, 1))
        self.query_end.setDate(QDate(9999, 12, 31))
        self.refresh_records()

    def selected_record_id(self):
        row = self.query_table.currentRow()
        if row < 0:
            return None
        item = self.query_table.item(row, 0)
        return item.data(Qt.UserRole) if item else None

    def edit_selected_record(self):
        record_id = self.selected_record_id()
        if record_id is None:
            QMessageBox.information(
                self, "未选择记录", "请先在列表中选择一条台账记录。")
            return
        if record_id != self.current_record_id and not self.confirm_discard_entry():
            return
        self._open_record(record_id)

    def delete_selected_record(self):
        record_id = self.selected_record_id()
        if record_id is None:
            QMessageBox.information(
                self, "未选择记录", "请先在列表中选择一条台账记录。")
            return
        try:
            record = self.db.get_record(record_id)
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "无法读取台账", str(exc))
            return
        allowed, reason = self._entry_permission(record_id)
        if not allowed:
            QMessageBox.warning(self, "删除未执行", reason)
            return
        answer = QMessageBox.question(
            self, "删除确认",
            f"即将删除以下台账记录：\n\n"
            f"　　日期：{record['record_date']}\n"
            f"　　姓名：{record['name']}\n\n"
            "该操作不可撤销，删除后如需恢复只能从备份中找回。\n\n确定继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            try:
                self.db.delete_record(record_id, actor=self.current_user)
                if self.current_record_id == record_id:
                    self.new_record()
                self.refresh_records()
                self.statusBar().showMessage(f"台账 #{record_id} 已删除。", 5000)
            except PermissionError as exc:
                QMessageBox.warning(self, "删除未执行", str(exc))
            except sqlite3.Error as exc:
                QMessageBox.warning(self, "删除未完成", str(exc))

    def _first_enabled_channel(self):
        return next((channel["name"] for channel in self.db.get_channels() if channel["enabled"]), "")

    def _reload_channel_combos(self):
        channels = self.db.get_channels()
        self.channel_enabled = {channel["name"]: channel["enabled"] for channel in channels}

        def fill(combo, include_all, current):
            combo.blockSignals(True)
            combo.clear()
            if include_all:
                combo.addItem("全部台账", "")
            for channel in channels:
                display = channel["name"] if channel["enabled"] else f'{channel["name"]}（已停用）'
                combo.addItem(display, channel["name"])
            if current is None:
                current = "" if include_all else self._first_enabled_channel()
            index = combo.findData(current)
            if index < 0:
                enabled_index = next(
                    (i for i in range(combo.count()) if combo.itemData(i) and self.channel_enabled.get(combo.itemData(i))),
                    0,
                )
                index = enabled_index
            combo.setCurrentIndex(index)
            combo.blockSignals(False)

        fill(self.channel_combo, False, self.channel_combo.currentData())
        fill(self.query_channel, True, self.query_channel.currentData())
        fill(self.export_channel, True, self.export_channel.currentData())
        if hasattr(self, "stats_channel"):
            fill(self.stats_channel, True, self.stats_channel.currentData())

    @staticmethod
    def _filter_name_table(table, text):
        keyword = text.strip().lower()
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            name = item.text().lower() if item else ""
            table.setRowHidden(row, bool(keyword) and keyword not in name)
        # 行隐藏/显示后强制单元格控件重新定位，避免按钮残留在旧行位置
        table.viewport().update()

    def _filter_package_table(self, text=None):
        """按「套餐名称 + 包含项目」过滤套餐表。

        与 `_filter_name_table` 只比第一列不同：套餐的"内容"在第二列，
        前台常按项目反查套餐（"哪些套餐含彩超"），所以两列都参与匹配。
        过滤条件留着不动，套餐增删改后重新载入时再套用一次，列表不会跳回全量。
        """
        search = text if text is not None else (
            self.package_search.text() if getattr(self, "package_search", None) else "")
        keyword = str(search).strip().lower()
        previous = getattr(self, "_package_filter_keyword", "")
        self._package_filter_keyword = keyword
        table = getattr(self, "package_table", None)
        if table is None:
            return
        matched = 0
        for row in range(table.rowCount()):
            if not keyword:
                table.setRowHidden(row, False)
                matched += 1
                continue
            texts = [(table.item(row, col).text() if table.item(row, col) else "")
                     for col in (0, 1)]
            hit = any(keyword in value.lower() for value in texts)
            table.setRowHidden(row, not hit)
            matched += 1 if hit else 0
        table.viewport().update()
        hint = getattr(self, "package_empty_hint", None)
        if hint is not None:
            hint.setVisible(bool(keyword) and matched == 0)
        if keyword:
            self.statusBar().showMessage(
                f"套餐模板：共 {table.rowCount()} 个，匹配「{search.strip()}」{matched} 个。", 4000)
        else:
            # 从"有搜索词"退回"无搜索词"时把常驻提示放回去，
            # 否则会一直挂着上一次的"匹配 0 个"；本来就无词则不动，别踩掉别的提示
            if previous:
                self.statusBar().showMessage(
                    getattr(self, "_default_status", ""))

    def _load_channel_settings(self):
        channels = self.db.get_channels()
        self.channel_table.setRowCount(len(channels))
        for row, channel in enumerate(channels):
            name_item = QTableWidgetItem(channel["name"])
            status_item = QTableWidgetItem("启用" if channel["enabled"] else "已停用")
            status_item.setTextAlignment(Qt.AlignCenter)
            self.channel_table.setItem(row, 0, name_item)
            self.channel_table.setItem(row, 1, status_item)
            button = QPushButton("停用" if channel["enabled"] else "启用")
            button.clicked.connect(lambda _checked=False, code=channel["code"]: self.toggle_channel(code))
            self.channel_table.setCellWidget(row, 2, button)
        self._filter_name_table(self.channel_table, self.channel_search.text())

    # ---------- 套餐模板维护 ----------

    def _load_package_settings(self):
        packages = self.db.get_packages()
        self.package_table.setRowCount(len(packages))
        for row, package in enumerate(packages):
            name_item = QTableWidgetItem(package["name"])
            name_item.setToolTip(package["note"] or package["name"])
            parts = []
            for line in package["items"]:
                label = line["name"] if line["quantity"] == 1 else f'{line["name"]}×{line["quantity"]}'
                if line["unit_price_cents"] is not None or line["final_amount_cents"] is not None:
                    label += "（专用价）"
                parts.append(label)
            summary = "、".join(parts) or "（空套餐）"
            summary_item = QTableWidgetItem(summary)
            summary_item.setToolTip(summary)
            if package.get("charge_cents") is None:
                charge_item = QTableWidgetItem("—")
                charge_item.setToolTip("未设打包价，按各项单价合计")
            else:
                charge_item = QTableWidgetItem(f'¥{package["charge_cents"] / 100:,.2f}')
                detail = sum(
                    (line["unit_price_cents"] or 0) * line["quantity"]
                    for line in package["items"])
                charge_item.setToolTip(
                    f'套用后这一单记 ¥{package["charge_cents"] / 100:,.2f}；'
                    f'各项单价合计 ¥{detail / 100:,.2f}（导出「金额」列按实收金额写）')
            charge_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            status_item = QTableWidgetItem("启用" if package["enabled"] else "已停用")
            status_item.setTextAlignment(Qt.AlignCenter)
            if not package["enabled"]:
                for widget_item in (name_item, summary_item, charge_item, status_item):
                    widget_item.setForeground(QColor(TEXT_DISABLED))
            self.package_table.setItem(row, 0, name_item)
            self.package_table.setItem(row, 1, summary_item)
            self.package_table.setItem(row, 2, charge_item)
            self.package_table.setItem(row, 3, status_item)
            self.package_table.setCellWidget(row, 4, self._package_action_widget(package))
        # 增删改之后重新载入，若搜索框里有词则继续过滤，避免列表"跳回全量"
        self._filter_package_table()

    def _package_action_widget(self, package):
        """套餐行末尾的操作列：编辑 / 停用·启用 / 删除。"""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(6, 2, 6, 2)
        layout.setSpacing(6)
        edit_button = QPushButton("编辑")
        edit_button.clicked.connect(
            lambda _checked=False, pid=package["id"]: self.edit_package_dialog(pid))
        toggle_button = QPushButton("停用" if package["enabled"] else "启用")
        toggle_button.clicked.connect(
            lambda _checked=False, pid=package["id"]: self.toggle_package(pid))
        delete_button = QPushButton("删除")
        delete_button.setObjectName("dangerButton")
        delete_button.clicked.connect(
            lambda _checked=False, pid=package["id"]: self.delete_package(pid))
        layout.addWidget(edit_button)
        layout.addWidget(toggle_button)
        layout.addWidget(delete_button)
        return container

    def add_package_dialog(self):
        dialog = PackageDialog(self.db, self)
        if dialog.exec() == QDialog.Accepted and dialog.result:
            self._save_package_result(dialog.result)

    def edit_package_dialog(self, package_id):
        try:
            package = self.db.get_package(package_id)
        except ValueError as exc:
            QMessageBox.warning(self, "无法编辑套餐", str(exc))
            self._load_package_settings()
            return
        dialog = PackageDialog(self.db, self, package)
        if dialog.exec() == QDialog.Accepted and dialog.result:
            self._save_package_result(dialog.result, package_id)

    def _save_package_result(self, result, package_id=None):
        try:
            self.db.save_package(
                result["name"], result["items"], result["note"],
                operator=self._operator_name(), package_id=package_id,
                charge_cents=result.get("charge_cents"))
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "套餐保存未完成", str(exc))
            return
        self._load_package_settings()
        self._refresh_entry_packages()
        action = "更新" if package_id else "新建"
        self.statusBar().showMessage(f'套餐「{result["name"]}」已{action}。', 5000)

    def toggle_package(self, package_id):
        try:
            package = self.db.get_package(package_id)
        except ValueError as exc:
            QMessageBox.warning(self, "操作未完成", str(exc))
            self._load_package_settings()
            return
        if package["enabled"]:
            answer = QMessageBox.question(
                self, "停用确认",
                f"即将停用套餐「{package['name']}」。\n\n"
                "停用后该套餐不再出现在登记页的套餐列表中，"
                "已记录的台账与明细不受影响。\n\n确定继续吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
        try:
            self.db.set_package_enabled(package_id, not package["enabled"])
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "操作未完成", str(exc))
            return
        self._load_package_settings()
        self._refresh_entry_packages()
        self.statusBar().showMessage(
            f'套餐“{package["name"]}”已{"启用" if not package["enabled"] else "停用"}。', 5000)

    def delete_package(self, package_id):
        try:
            package = self.db.get_package(package_id)
        except ValueError as exc:
            QMessageBox.warning(self, "操作未完成", str(exc))
            self._load_package_settings()
            return
        answer = QMessageBox.question(
            self, "删除确认",
            f"即将删除套餐模板「{package['name']}」。\n\n"
            "该操作仅删除模板本身，已记录的台账与明细不受影响，"
            "但删除后无法撤销。\n\n确定继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self.db.delete_package(package_id)
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "操作未完成", str(exc))
            return
        self._load_package_settings()
        self._refresh_entry_packages()
        self.statusBar().showMessage(f'套餐“{package["name"]}”已删除。', 5000)

    def add_channel_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("新增台账类型")
        dialog.setMinimumWidth(380)
        layout = QFormLayout(dialog)
        name_edit = QLineEdit()
        name_edit.setPlaceholderText("例如：周末团检")
        layout.addRow("类型名称", name_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("添加")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        name_edit.setFocus()
        if dialog.exec() == QDialog.Accepted:
            try:
                self.db.add_channel(name_edit.text())
                self._load_channel_settings()
                self._reload_channel_combos()
                self.statusBar().showMessage("台账类型已添加。", 5000)
            except (ValueError, sqlite3.Error) as exc:
                QMessageBox.warning(self, "添加未完成", str(exc))

    def toggle_channel(self, code):
        channels = self.db.get_channels()
        channel = next((x for x in channels if x["code"] == code), None)
        if channel is None:
            return
        if channel["enabled"] and sum(1 for x in channels if x["enabled"]) == 1:
            QMessageBox.warning(
                self, "停用未执行", "系统至少需保留一个启用的台账类型。")
            return
        if channel["enabled"]:
            answer = QMessageBox.question(
                self, "停用确认",
                f"即将停用台账类型「{channel['name']}」。\n\n"
                "停用后不能再新增该类型台账，历史记录与导出结果不受影响。\n\n确定继续吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
        try:
            self.db.set_channel_enabled(code, not channel["enabled"])
            self._load_channel_settings()
            self._reload_channel_combos()
            action = "启用" if not channel["enabled"] else "停用"
            self.statusBar().showMessage(f'台账类型“{channel["name"]}”已{action}。', 5000)
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "操作未完成", str(exc))

    def _load_price_settings(self):
        items = self.db.get_items()
        self.price_widgets.clear()
        self.price_table.setRowCount(len(items))
        for row, item in enumerate(items):
            name_item = QTableWidgetItem(item["name"])
            name_item.setFlags(name_item.flags() & ~Qt.ItemIsEditable)
            self.price_table.setItem(row, 0, name_item)
            price = QDoubleSpinBox()
            price.setRange(0, 9999999.99)
            price.setDecimals(2)
            price.setValue(item["price_cents"] / 100)
            price.setSuffix(" 元")
            price.setAlignment(Qt.AlignCenter)
            quantity = QSpinBox()
            quantity.setRange(1, 999)
            quantity.setValue(int(item.get("default_quantity", 1) or 1))
            quantity.setSuffix(" 份")
            quantity.setAlignment(Qt.AlignCenter)
            self.price_table.setCellWidget(row, 1, price)
            self.price_table.setCellWidget(row, 2, quantity)
            disabled_color = QColor(TEXT_DISABLED)
            # 停用状态优先于"模板固定"：否则固定项目停用后状态列仍写着"模板固定"，
            # 用户看不出到底停没停。
            if not item["enabled"]:
                status_text = "已停用"
            elif item["is_fixed"]:
                status_text = "固定"   # 半栏宽度下"模板固定"会把操作列挤出可视区
            else:
                status_text = "启用"
            status_item = QTableWidgetItem(status_text)
            status_item.setFlags(status_item.flags() & ~Qt.ItemIsEditable)
            status_item.setTextAlignment(Qt.AlignCenter)
            status_item.setToolTip(
                "已停用：不再出现在登记下拉里；导出的固定列与历史记录都不变。"
                if not item["enabled"] else
                ("模板固定项目：可改价、可停用，不可删除（导出模板的固定列）。"
                 if item["is_fixed"] else "自定义项目：可停用，未被台账引用时也可删除。"))
            if not item["enabled"]:
                name_item.setForeground(disabled_color)
                status_item.setForeground(disabled_color)
            self.price_table.setItem(row, 3, status_item)
            self.price_table.setCellWidget(row, 4, self._item_action_widget(item))
            self.price_widgets[item["code"]] = (price, quantity)
        self._filter_name_table(self.price_table, self.item_search.text())

    def add_item_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("新增体检项目")
        dialog.setMinimumWidth(420)
        layout = QFormLayout(dialog)
        name_edit = QLineEdit()
        name_edit.setPlaceholderText("例如：心脏彩超")
        price = QDoubleSpinBox()
        price.setRange(0, 9999999.99)
        price.setDecimals(2)
        price.setValue(0)
        price.setSuffix(" 元")
        quantity = QSpinBox()
        quantity.setRange(1, 999)
        quantity.setValue(1)
        quantity.setSuffix(" 份/次")
        layout.addRow("项目名称", name_edit)
        layout.addRow("默认单价（收费）", price)
        layout.addRow("默认数量（部位/次数）", quantity)
        layout.addRow(QLabel("折后金额（给科室的诊断费）每人折扣不同，登记时再填。"))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("添加")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        name_edit.setFocus()
        if dialog.exec() == QDialog.Accepted:
            try:
                code = self.db.add_item(
                    name_edit.text(), cents(price.value()), 0, quantity.value()
                )
                self._load_price_settings()
                self._refresh_entry_item_prices()
                self.item_combo.setCurrentIndex(self.item_combo.findData(code))
                self.statusBar().showMessage("项目已添加，可在台账登记中直接使用。", 5000)
            except (ValueError, sqlite3.Error) as exc:
                QMessageBox.warning(self, "添加未完成", str(exc))

    def _item_action_widget(self, item):
        """项目行末尾的操作列：编辑 / 停用·启用 / 删除。"""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(6, 2, 6, 2)
        layout.setSpacing(6)
        edit_button = QPushButton("编辑")
        edit_button.clicked.connect(lambda _checked=False, code=item["code"]: self.edit_item_dialog(code))
        toggle_button = QPushButton("停用" if item["enabled"] else "启用")
        toggle_button.clicked.connect(lambda _checked=False, code=item["code"]: self.toggle_item(code))
        delete_button = QPushButton("删除")
        delete_button.setObjectName("dangerButton")
        delete_button.clicked.connect(lambda _checked=False, code=item["code"]: self.delete_item(code))
        if item["is_fixed"]:
            # 模板固定项目是导出模板的固定列，不能删除（删了列结构就错位）。
            # 但"停用"必须可用：停用只是不再出现在登记下拉，导出列和历史都不变。
            # 之前两者一起禁用，用户点上去毫无反应，只当是按钮坏了。
            delete_button.setEnabled(False)
            delete_button.setToolTip(
                "模板固定项目是导出模板的固定列，不能删除；\n如不再使用，请点左侧「停用」。")
        layout.addWidget(edit_button)
        layout.addWidget(toggle_button)
        layout.addWidget(delete_button)
        return container

    def edit_item_dialog(self, code):
        item = next((x for x in self.db.get_items() if x["code"] == code), None)
        if item is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f'编辑项目：{item["name"]}')
        dialog.setMinimumWidth(430)
        layout = QFormLayout(dialog)

        name_edit = QLineEdit(item["name"])
        if item["is_fixed"]:
            name_edit.setReadOnly(True)
            name_edit.setToolTip("模板固定项目名称不可修改，只能调整价格。")
        price = QDoubleSpinBox()
        price.setRange(0, 9999999.99)
        price.setDecimals(2)
        price.setValue(item["price_cents"] / 100)
        price.setSuffix(" 元")
        quantity = QSpinBox()
        quantity.setRange(1, 999)
        quantity.setValue(int(item["default_quantity"] or 1))
        quantity.setSuffix(" 份/次")

        layout.addRow("项目名称", name_edit)
        layout.addRow("默认单价（收费）", price)
        layout.addRow("默认数量（部位/次数）", quantity)
        note = QLabel("折后金额（给科室的诊断费）不再设默认值——每个人的折扣比例不同，"
                      "登记时在明细里直接填。"
                      "\n保存后立即生效并刷新列表；列表里尚未保存的改动会被这里的值覆盖。")
        note.setWordWrap(True)
        layout.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)

        if dialog.exec() != QDialog.Accepted:
            return
        try:
            self.db.update_item(
                code,
                name=None if item["is_fixed"] else name_edit.text(),
                price_cents=cents(price.value()),
                refund_cents=0,
                default_quantity=quantity.value(),
            )
            self._load_price_settings()
            self._refresh_entry_item_prices()
            new_name = name_edit.text().strip() or item["name"]
            self.statusBar().showMessage(f'项目“{new_name}”已更新。', 6000)
            QMessageBox.information(
                self, "保存成功",
                f"项目「{new_name}」已更新：单价 ¥{price.value():,.2f}、默认数量 {quantity.value()}。\n"
                "历史台账金额不受影响。",
            )
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "保存未完成", str(exc))

    def delete_item(self, code):
        item = next((x for x in self.db.get_items() if x["code"] == code), None)
        if item is None:
            return
        if item["is_fixed"]:
            QMessageBox.warning(
                self, "删除未执行",
                "模板固定项目不支持删除。如不再使用，请改用「停用」功能。")
            return
        usage = self.db.item_usage(code)
        if usage["records"]:
            QMessageBox.warning(
                self, "删除未执行",
                f"项目「{item['name']}」已被 {usage['records']} 条历史台账引用"
                f"（共 {usage['lines']} 行明细），删除将导致这些记录失去项目信息。\n\n"
                "如不再新增该项目，请改用「停用」：停用后该项目不再出现在登记页的项目列表中，"
                "历史数据保持不变。",
            )
            return
        answer = QMessageBox.question(
            self, "删除确认",
            f"即将删除体检项目「{item['name']}」。\n\n"
            "该项目尚未被任何台账使用，删除后无法恢复。\n\n确定继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self.db.delete_item(code)
            self._load_price_settings()
            self._refresh_entry_item_prices()
            self.statusBar().showMessage(f'项目“{item["name"]}”已删除。', 6000)
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "删除失败", str(exc))

    def toggle_item(self, code):
        item = next((x for x in self.db.get_items() if x["code"] == code), None)
        if item is None:
            QMessageBox.warning(
                self, "项目不存在", "该项目可能已被删除，项目列表将自动刷新。")
            self._load_price_settings()
            return
        if item["enabled"]:
            answer = QMessageBox.question(
                self, "确认停用", f'确定停用项目“{item["name"]}”吗？\n停用后不能再新增该项目，历史记录和导出不受影响。',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
        try:
            self.db.set_item_enabled(code, not item["enabled"])
            self._load_price_settings()
            self._refresh_entry_item_prices()
            action = "启用" if not item["enabled"] else "停用"
            self.statusBar().showMessage(f'项目“{item["name"]}”已{action}。', 5000)
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "操作未完成", str(exc))

    def save_prices(self):
        try:
            values = []
            for code, (price, quantity) in self.price_widgets.items():
                values.append({
                    "code": code,
                    "price_cents": cents(price.value()),
                    "refund_cents": 0,
                    "default_quantity": quantity.value(),
                })
            self.db.update_prices(values)
            self._refresh_entry_item_prices()
            self.statusBar().showMessage("价格设置已保存，历史记录未受影响。", 6000)
            QMessageBox.information(
                self, "保存成功",
                "默认单价与默认数量已保存。\n"
                "此后新增的项目将采用新设置，历史台账金额保持不变。",
            )
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "保存未完成", str(exc))

    def reset_prices(self):
        answer = QMessageBox.question(
            self, "恢复默认值",
            "即将把价格设置恢复为模板初始值。\n\n"
            "该操作不会修改任何历史台账，仅影响之后新增的项目。\n\n确定继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self.db.reset_prices()
            self._load_price_settings()
            self._refresh_entry_item_prices()
            self.statusBar().showMessage("价格设置已恢复为模板默认值。", 5000)

    def choose_export_path(self):
        default_name = f"体检台账_{date.today():%Y%m%d}.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, "导出 Excel", default_name, "Excel 工作簿 (*.xlsx)")
        if path:
            self.export_path.setText(path)

    def _do_export(self, path, filters):
        from .exporter import export_excel  # 同上：openpyxl 按需加载

        if not path:
            QMessageBox.information(
                self, "未选择保存位置", "请先选择 Excel 文件的保存位置。")
            return
        try:
            count = export_excel(self.db, path, **filters)
            self.statusBar().showMessage(f"已导出 {count} 条记录到 {path}", 7000)
            QMessageBox.information(self, "导出完成", f"已导出 {count} 条台账记录。\n\n{path}")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "导出未完成", str(exc))

    def export_query_records(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "导出筛选结果", f"体检台账_{date.today():%Y%m%d}.xlsx", "Excel 工作簿 (*.xlsx)"
        )
        if path:
            self._do_export(path, self._query_filters())

    def export_data_tab_records(self):
        self._do_export(
            self.export_path.text(),
            {
                "channel": self.export_channel.currentData() or "",
                "start_date": self.export_start.date().toString("yyyy-MM-dd"),
                "end_date": self.export_end.date().toString("yyyy-MM-dd"),
            },
        )

    def _refresh_backup_hint(self):
        """刷新自动备份提示：最近一次备份时间 + 目录。没有备份时如实说"没有"。"""
        if not hasattr(self, "auto_backup_label"):
            return
        newest = latest_backup(self.db.path)
        folder = backup_directory(self.db.path)
        if newest is None:
            text = f"自动备份：尚无备份（每次启动/退出各做一次）；目录：{folder}"
        else:
            stamp = datetime.fromtimestamp(newest.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            total = len(list_backups(self.db.path))   # 与备份模块同一口径，空文件不算
            text = (f"自动备份：最近一次 {stamp}（共 {total} 份，保留最近 30 份）；"
                    f"目录：{folder}")
        self.auto_backup_label.setText(text)

    def backup_database(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "备份数据库", f"体检台账备份_{date.today():%Y%m%d}.db", "SQLite 数据库 (*.db)"
        )
        if path:
            try:
                self.db.backup(path)
                self._refresh_backup_hint()
                QMessageBox.information(
                    self, "备份完成", f"数据库已成功备份至：\n{path}")
            except (OSError, sqlite3.Error, ValueError) as exc:
                QMessageBox.warning(self, "备份未完成", str(exc))
