# -*- coding: utf-8 -*-
"""为《使用手册》拍 v1.11.1 的真实界面截图。

和旧手册的区别：v1.11 把套餐模板拆成了独立栏目（左侧 6 项）、登记页换了位、
价格页改成上下排列，旧图已经对不上界面，必须重拍。

    QT_SCALE_FACTOR=2 python capture_manual_shots.py

输出到 `体检中心台账-使用手册/assets/`（同名覆盖），2 倍像素密度，
投屏放大不发虚。生产库只复制不写入。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "2")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

import app as appmod  # noqa: E402
from ledger.accounts import LoginDialog  # noqa: E402
from ledger.database import Database  # noqa: E402
from ledger.main_window import MainWindow  # noqa: E402

OUT = Path(__file__).parent / "体检中心台账-使用手册" / "assets"
WIN_W, WIN_H = 1420, 900


def pump(app, times=8):
    for _ in range(times):
        app.processEvents()


def pick_showcase_record(db):
    """挑一条有 2 个以上项目的记录做登记页示意，画面更接近真实一笔账。"""
    best = None
    for record in db.list_records():
        full = db.get_record(record["id"])
        count = len(full["items"])
        if count >= 2:
            best = record["id"]
            if count >= 3:
                break
    return best


def main() -> int:
    app = QApplication([])
    app.setStyle("Fusion")
    appmod.configure_font(app)
    app.setStyleSheet(appmod.STYLE)

    prod = Path(os.environ.get("LOCALAPPDATA", "")) / "体检中心台账" / "ledger.db"
    tmp = Path(tempfile.mkdtemp()) / "manual.db"
    if prod.exists():
        shutil.copy2(prod, tmp)
    db = Database(tmp)

    OUT.mkdir(parents=True, exist_ok=True)

    # 登录页：固定宽 700，高度由内容决定
    login = LoginDialog(db)
    login.show()
    pump(app)
    login.adjustSize()
    pump(app)
    login.grab().save(str(OUT / "login.png"))
    print("  login.png", login.size().width(), "x", login.size().height())
    login.close()

    admin = db.verify_user("李刻勤", "1234") or {"id": 1, "name": "李刻勤", "is_admin": True}
    win = MainWindow(db, admin)
    win.resize(WIN_W, WIN_H)
    win.show()
    pump(app)

    record_id = pick_showcase_record(db)
    if record_id is not None:
        win._open_record(record_id)

    # 数据管理页会把库里真实路径印在界面上，这里跑的是临时副本，
    # 直接拍会印出一串 Temp 路径。截图前换成示意文案（只影响这张图）。
    from PySide6.QtWidgets import QLabel  # noqa: PLC0415

    real_path = str(db.path)
    for label in win.findChildren(QLabel):
        if label.text() == real_path:
            label.setText(r"C:\Users\<用户名>\AppData\Local\体检中心台账\ledger.db")
    win.auto_backup_label.setText(
        "自动备份：最近一次 今天 08:30 · 现有 12 份。"
        r"每次启动/退出各做一次，目录 C:\Users\<用户名>\AppData\Local\体检中心台账\backups，保留最近 30 份。"
    )

    pages = [
        (0, "entry.png"),
        (1, "query.png"),
        (2, "stats.png"),
        (3, "price.png"),
        (4, "package.png"),
        (5, "data.png"),
    ]
    for index, name in pages:
        win.nav.setCurrentIndex(index)
        pump(app)
        pix = win.grab()
        # 状态栏显示的是"数据保存位置"（这里是临时库路径），
        # 手册里放这条路径只会让人困惑，按状态栏高度裁掉。
        dpr = pix.devicePixelRatio() or 1
        crop = int(win.statusBar().height() * dpr)
        pix = pix.copy(0, 0, pix.width(), pix.height() - crop)
        pix.save(str(OUT / name))
        print(f"  {name} {pix.width()}x{pix.height()}")

    win.close()
    print("截图完成：", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
