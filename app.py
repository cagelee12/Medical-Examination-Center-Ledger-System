import sys
from pathlib import Path


def _fail_loudly(exc):
    """组件缺失/损坏时给前台一句人话，而不是一整屏 Python traceback。

    最常见的两种原因：拷贝不完整（只替换了 exe，`_internal` 还是旧的），
    或杀毒软件把 `_internal/shiboken6/Shiboken.pyd` 这类扩展模块隔离成了 0 字节。
    这里用 ctypes 弹窗——它不依赖 Qt，所以在 PySide6 自身起不来时仍然管用。
    """
    import ctypes  # noqa: PLC0415 - 只在这条故障路径上才需要

    text = (
        "软件组件缺失或损坏，无法启动。\n\n"
        "常见原因：\n"
        "1. 拷贝不完整——例如只换了 exe，_internal 文件夹还是旧版本的；\n"
        "2. 杀毒软件把 _internal 里的组件隔离或清空了。\n\n"
        "处理办法：把整个「体检中心台账」文件夹删掉，\n"
        "重新解压完整的压缩包（不要只覆盖 exe），再双击运行。\n\n"
        f"技术细节：{exc}"
    )
    ctypes.windll.user32.MessageBoxW(None, text, "体检中心台账 · 无法启动", 0x10)


try:
    from PySide6.QtCore import Qt, QTranslator
    from PySide6.QtGui import QFont, QFontDatabase, QGuiApplication, QIcon
    from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

    from ledger import backup, diagnostics, seed, single_instance
    from ledger.accounts import LoginDialog
    from ledger.constants import APP_VERSION
    from ledger.database import Database
    from ledger.main_window import MainWindow
except (ImportError, OSError) as _exc:  # pragma: no cover - 只在交付机环境损坏时触发
    _fail_loudly(_exc)
    raise SystemExit(1) from _exc


def resource_path(relative):
    """兼容源码运行与 PyInstaller 打包后的资源路径。"""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / relative


# 主题：方案B · 藏蓝账簿 / v2 精修（2026-11-08）
# 设计取向：冷纸白底 + 白色圆角卡片 + 深藏蓝侧栏 + 铜金单一强调 + 深藏蓝大数字。
# v2 只做参数级精修，不换色、不换导航：控件命中区 30px（主按钮 36px）、
# 行高统一 34px、金额等宽右对齐、状态色与品牌色分离。
# 色值与尺寸的唯一真源见 artifacts/UI方案/v2-藏蓝精修/theme.tokens.json，
# 由 tools/build_qss.py 校验本段与 token 是否漂移。
# 铜金只出现在侧栏选中态；其余一律中性，状态色（待查/一致/拒收）与品牌色分离。
STYLE = """
QWidget { font-family: "Microsoft YaHei", "微软雅黑"; font-size: 14px; color: #0F1B2B; }
QMainWindow, QStackedWidget, QWidget#centralwidget { background: #F3F6FA; }
QLabel { background: transparent; }
QLabel#appTitle { font-size: 26px; font-weight: 700; color: #0F1B2B; }
QLabel#subtitle { color: #46586E; font-size: 13px; }
QLabel#devNote { color: #5E6C80; font-size: 12px; }
QLabel#badge { background: #EDF3F9; color: #1B4368; border: 1px solid #CFE0EF; border-radius: 14px; padding: 6px 12px; font-weight: 600; }
QLabel#sectionTitle { font-size: 17px; font-weight: 700; color: #0F1B2B; }
QLabel#amountPreview { color: #1B4368; font-weight: 700; min-width: 240px; }
QLabel#totalAmount { font-size: 23px; font-weight: 700; color: #16283F; }
QLabel#summaryLabel { font-size: 15px; font-weight: 600; color: #46586E; }
QLabel#autosaveLabel { color: #1B4368; font-weight: 700; padding-left: 16px; }
QFrame#card { background: #FFFFFF; border: 1px solid #E1E7EF; border-radius: 14px; }
/* 左侧纵向栏目菜单：整块深藏蓝，选中项用半透明铜金底 + 左侧铜金竖条 */
QFrame#navCard { background: #16283F; border: 1px solid #16283F; border-radius: 14px; }
/* ---- 登录页：左右分栏卡片，左侧深藏蓝品牌区 + 右侧登录表单 ---- */
QDialog { background: #F3F6FA; }
QFrame#loginCard { background: #FFFFFF; border-radius: 16px; }
QFrame#loginBrand { background: #16283F; border-top-left-radius: 16px; border-bottom-left-radius: 16px; }
QLabel#loginBrandLogo { background: rgba(185, 142, 78, 51); color: #E8C89A; border: 1px solid #B98E4E; border-radius: 11px; font-size: 19px; font-weight: 700; }
QLabel#loginBrandTitle { color: #FFFFFF; font-size: 23px; font-weight: 700; }
QLabel#loginBrandSub { color: #B98E4E; font-size: 13px; font-weight: 700; }
QLabel#loginBrandPoint { color: #B7C8DC; font-size: 13px; }
QLabel#loginBrandFoot { color: #7E94AE; font-size: 12px; }
QLabel#loginWelcome { color: #0F1B2B; font-size: 22px; font-weight: 700; }
QLabel#loginWelcomeSub { color: #5E6C80; font-size: 13px; }
QLabel#loginFieldLabel { color: #46586E; font-size: 13px; font-weight: 600; }
QLabel#loginHintBox { background: #F6F8FB; border: 1px solid #E1E7EF; border-radius: 8px; padding: 10px 12px; color: #5E6C80; font-size: 12px; }
QLabel#loginFootNote { color: #5E6C80; font-size: 12px; }
QPushButton#loginButton { background: #26578B; color: #FFFFFF; border: 0; border-radius: 8px; padding: 11px 0; min-height: 36px; font-size: 15px; font-weight: 700; }
QPushButton#loginButton:hover { background: #1B4368; }
QPushButton#loginButton:pressed { background: #16283F; }
QPushButton#loginQuietButton { background: transparent; border: 0; color: #5E6C80; font-size: 13px; padding: 4px 6px; }
QPushButton#loginQuietButton:hover { color: #1B4368; }
QPushButton#navButton { text-align: left; padding: 10px 16px; border: 0; border-radius: 10px; background: transparent; color: #B7C8DC; font-weight: 600; }
QPushButton#navButton:hover { background: rgba(255, 255, 255, 18); color: #FFFFFF; }
QPushButton#navButton:checked { background: rgba(185, 142, 78, 51); color: #FFFFFF; border-left: 3px solid #B98E4E; }
/* 表格右上角「全屏查看」：轻量按钮，不与主操作按钮抢层级 */
QPushButton#fullscreenButton { padding: 5px 12px; min-height: 20px; font-size: 13px; color: #1B4368; border: 1px solid #CFE0EF; background: #F8FBFD; }
QPushButton#fullscreenButton:hover { background: #EDF3F9; border-color: #9ABAD6; }
QDialog#fullscreenDialog { background: #F3F6FA; }
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: 0; }
QScrollArea#pageScroll > QWidget > QWidget { background: transparent; }
QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox { background: #FFFFFF; border: 1px solid #C8D2E0; border-radius: 8px; padding: 8px 12px; min-height: 30px; selection-background-color: #26578B; }
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid #26578B; }
QPushButton { background: #FFFFFF; border: 1px solid #C8D2E0; border-radius: 8px; padding: 10px 18px; min-height: 30px; font-weight: 600; color: #22344B; }
QPushButton:hover { background: #F6F9FD; border-color: #B9C6D6; }
QPushButton#primaryButton { background: #26578B; color: #FFFFFF; border: 1px solid #26578B; min-height: 36px; }
QPushButton#primaryButton:hover { background: #1B4368; }
QPushButton#dangerButton { color: #A32A22; border-color: #E4C8C4; }
QPushButton#dangerButton:hover { background: #FBEDEB; }
QTableWidget { background: #FFFFFF; alternate-background-color: #FBFCFE; border: 1px solid #E1E7EF; border-radius: 10px; gridline-color: #EDF1F6; selection-background-color: #EEF4FA; selection-color: #0F1B2B; }
QHeaderView::section { background: #F6F8FB; color: #46586E; border: 0; border-right: 1px solid #EDF1F6; border-bottom: 1px solid #E1E7EF; padding: 9px 6px; font-weight: 700; }
QTableCornerButton::section { background: #F6F8FB; border: 0; }
QStatusBar { background: #FAFCFE; color: #46586E; }
QScrollBar:vertical { background: #F3F6FA; width: 11px; margin: 0; }
QScrollBar::handle:vertical { background: #C8D2E0; border-radius: 5px; min-height: 25px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""


def configure_font(app):
    for path in (Path("C:/Windows/Fonts/msyh.ttc"), Path("C:/Windows/Fonts/simhei.ttf")):
        if path.exists():
            font_id = QFontDatabase.addApplicationFont(str(path))
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                app.setFont(QFont(families[0], 10))
                return
    app.setFont(QFont("Microsoft YaHei", 10))


def install_ui_translation(app):
    """把 Qt 标准按钮（Yes / No / OK）换成正式的中文措辞。

    QMessageBox 的按钮文字来自 Qt 自身（QPlatformTheme），英文环境跑出来就是
    "Yes / No"。这里加载 assets/ui_zh_CN.qm 覆盖成「确认 / 取消 / 确定 / 关闭」。

    为什么走翻译文件而不是自绘对话框：系统里有 80 多处 QMessageBox 调用，
    改成自定义控件要连带改几十处测试的 mock，风险远大于收益；翻译只在显示层
    生效，调用代码与测试断言都不受影响。

    Returns:
        翻译器对象本身。**必须持有**，被垃圾回收后翻译立即失效。
    """
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    target = base / "assets" / "ui_zh_CN.qm"
    translator = QTranslator(app)
    if translator.load(str(target)):
        app.installTranslator(translator)
        return translator
    # 用 WARNING：按钮退回英文 Yes/No 是可以容忍的降级，但必须能在日志里一眼看到
    diagnostics.log_warning("界面翻译未加载，弹窗按钮将显示英文：%s", target)
    return None


def main():
    # 必须在 QApplication 构造前设置，构造之后再设不生效
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("体检中心台账")
    app.setStyle("Fusion")
    configure_font(app)
    app.setStyleSheet(STYLE)

    # 日志必须先装：下面装翻译时如果 .qm 缺失，要用 WARNING 记进日志文件。
    # 装晚了（以前就是这样）那条 WARNING 只打到 stderr——打包成窗口程序后
    # stderr 没人看得见，偏偏"翻译没加载"正是最需要查的那条。
    # setup_logging 不依赖 QApplication，提前调用没有副作用。
    diagnostics.setup_logging(APP_VERSION)

    # 必须在任何窗口弹出之前装好，按钮文字才会是中文
    _ui_translator = install_ui_translation(app)

    diagnostics.install_excepthook()
    diagnostics.install_qt_message_handler()

    # 单实例：读-改-写模型下双开会导致"删了又回来"，一个锁文件就能避免。
    # 返回值必须持有到程序结束，对象被回收即释放锁。
    # 注意要区分「真的有人在跑」和「锁文件压根没建起来」：以前两者都提示
    # "已经在运行"，前台去任务栏永远找不到那个窗口，只会以为软件坏了。
    instance_lock, lock_kind, lock_reason = single_instance.acquire_detail()
    if lock_kind == "held":
        diagnostics.log_event("已有实例在运行：%s，本次启动退出", lock_reason)
        QMessageBox.information(
            None, "程序已在运行",
            "体检中心台账已有一个实例正在运行。\n\n"
            "系统同一时间仅允许运行一个实例，以避免多窗口同时写库造成数据覆盖"
            "（例如一方删除的记录被另一方保存时重新带回）。\n\n"
            f"当前占用：{lock_reason}\n\n"
            "请在任务栏切换到已打开的窗口。若任务栏中未找到，"
            "可在任务管理器中结束「体检中心台账.exe」进程后重新启动。")
        return
    if lock_kind == "failed":
        diagnostics.log_event("单实例锁不可用：%s；本次照常启动，请只开一个窗口", lock_reason)
        QMessageBox.warning(
            None, "单实例保护未生效",
            "程序未能创建单实例锁文件，因此本次无法阻止同时运行多个窗口。\n\n"
            f"原因：{lock_reason}\n\n"
            "程序将继续启动。请务必只运行一个窗口，否则多个窗口可能互相覆盖数据。\n"
            "若该提示反复出现，通常为安全软件拦截，或用户数据目录"
            "（%LOCALAPPDATA%\\体检中心台账）权限异常所致。")
    elif lock_reason:
        diagnostics.log_event("单实例检查降级：%s", lock_reason)

    icon_path = resource_path("assets/icon.png")
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))
    db = Database()
    diagnostics.log_event("数据库 %s", db.path)
    # 账户在数据库里，而数据库在用户目录下——换了电脑就是空的。
    # 首次运行（一个人都没有）时按程序目录的 accounts_seed.json 批量建号，
    # 已有账户的库不会被改动。
    seed.apply_account_seed(db)
    # 启动快照：保证"昨天以前的数据"至少有一份可回退的备份
    backup.startup_backup(db.path)

    login = LoginDialog(db)
    if login.exec() != QDialog.Accepted or not login.user:
        diagnostics.log_event("未登录退出")
        backup.exit_backup(db.path)
        return  # 未登录直接退出
    diagnostics.log_event("登录成功 账户=%s 管理员=%s",
                          login.user["name"], bool(login.user.get("is_admin")))
    window = MainWindow(db, login.user)
    # 矮屏（如 1366×768、1080p@125% 缩放）直接最大化，换取可用高度。
    # v2：不再写死 820，改按「窗口最小高度 + 标题栏/任务栏余量」判断。
    # 当前布局 minimumSizeHint 实测约 784px，+80 余量 = 864；
    # 1600×900@100% 的可用高度约 860 也会触发最大化，底部合计条不会再被截掉。
    screen = app.primaryScreen()
    available = screen.availableGeometry() if screen else None
    chrome = 80
    needed = window.minimumSizeHint().height() + chrome
    if available and available.height() <= needed:
        window.showMaximized()
    else:
        window.show()
    exit_code = app.exec()
    # 退出前补一份：覆盖"本次开机后新录入/修改"的数据
    backup.exit_backup(db.path)
    diagnostics.log_event("正常退出 code=%s", exit_code)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
