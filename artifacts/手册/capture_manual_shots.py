# -*- coding: utf-8 -*-
"""为《使用手册》拍 v1.13 的真实界面截图。

界面每个版本都在变（v1.12 折后手填、v1.13 统计页改实收口径），旧图对不上就必须重拍。

    QT_SCALE_FACTOR=2 python capture_manual_shots.py

输出到 `体检中心台账-使用手册/assets/`（同名覆盖），2 倍像素密度，投屏放大不发虚。
**生产库只复制、不写入**：所有演示账都写在临时副本上。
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


def seed_demo(db):
    """在**副本**上重建一组演示账。

    生产库里是用户自己的测试记录（姓名还叫"测试3"），放进手册不合适。
    这里先清掉记录，再照着真实业务写几笔：自来水公司的体检、顺丰的入职、
    散客的单项，套餐就用库里现成的「健康证（食品）」「顺丰入职」。
    项目、价格、套餐、账户都不动，所以价格页/套餐页仍是真实数据。
    """
    with db.session() as conn:
        conn.execute("DELETE FROM record_items")
        conn.execute("DELETE FROM records")

    demo = [
        ("2026-11-09", "单位刷卡", "市自来水公司", "张伟", "健康证（食品）", 8000, [
            ("general", 1, 0, 0), ("chest", 1, 4700, 800), ("lab", 1, 11300, 2600)]),
        ("2026-11-09", "单位刷卡", "市自来水公司", "李娜", "健康证（食品）", 8000, [
            ("general", 1, 0, 0), ("chest", 1, 4700, 800), ("lab", 1, 11300, 2600)]),
        ("2026-11-09", "钱条", "", "王强", "", None, [
            ("ultrasound", 1, 35100, 9000)]),
        ("2026-11-10", "单位刷卡", "顺丰速运", "刘敏", "顺丰入职", 7200, [
            ("general", 1, 0, 0), ("chest", 1, 4700, 700), ("ecg", 1, 2500, 300)]),
        ("2026-11-10", "禾连", "阳光小学", "陈静", "", None, [
            ("lab", 1, 11300, 3000)]),
        ("2026-11-10", "单位刷卡", "阳光小学", "赵磊", "健康证（食品）", 8000, [
            ("general", 1, 0, 0), ("chest", 1, 4700, 800), ("lab", 1, 11300, 2600)]),
    ]
    showcase = None
    for day, channel, unit, name, package, charge, lines in demo:
        record_id = db.create_record(
            day, channel, unit, name,
            [{"code": code, "quantity": qty, "unit_price_cents": price,
              "final_amount_cents": final} for code, qty, price, final in lines],
            operator="李刻勤", charge_cents=charge, package_name=package)
        if len(lines) >= 3 and showcase is None:
            showcase = record_id
    return showcase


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

    record_id = seed_demo(db)
    win.refresh_records()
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
        if index == 2:
            # 统计页：看全部区间，并选中第一个项目，下面的明细表才有内容可拍
            win.apply_stats_range(0)
            pump(app)
            win.refresh_stats()
            pump(app)
            if win.stats_item_table.rowCount():
                win.stats_item_table.selectRow(0)
                pump(app)
            else:
                win.stats_item_table.setRowCount(0)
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
