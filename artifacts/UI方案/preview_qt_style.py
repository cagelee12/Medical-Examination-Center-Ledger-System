# -*- coding: utf-8 -*-
"""用真实 Qt 窗口验证「方案 B 藏蓝」已经落地 —— 只读产品代码，不修改任何数据。

与早期版本的区别：**样式表直接读 `app.STYLE`**。以前是从落地规格.md 里抽代码块，
那只能在"代码还没改"的阶段用来预演；现在代码已经改完，产品代码本身就是唯一真相，
再读文档就成了两份可以各自漂移的副本。

    python preview_qt_style.py

输出：`方案B-藏蓝/Qt实测/` 下的 5 张整窗截图 + 一份取样自检结果。
生产库只复制不写入。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import (QApplication, QDoubleSpinBox, QGraphicsDropShadowEffect,  # noqa: E402
                               QLineEdit, QPushButton)

import app as appmod  # noqa: E402
from ledger.accounts import LoginDialog  # noqa: E402
from ledger.database import Database  # noqa: E402
from ledger.main_window import MainWindow  # noqa: E402

HERE = Path(__file__).parent
OUT = HERE / "方案B-藏蓝" / "Qt实测"
PAGES = ["01-台账登记", "02-记录查询", "03-统计", "04-价格与项目设置", "05-数据管理"]

# 换主题时必须清干净的旧色（紫罗兰 / 医疗青绿）
STALE = ("#7C5CFC", "#6D4AFF", "#EFEAFE", "#DDD2FC", "#B9A6FA", "#F4F5FB",
         "#23235C", "#3D3A8F", "#2B2A5E", "#EDE9FE", "#E3E0F3", "#F4F1FE",
         "#0E9384", "#F2F7F7", "#2563EB")


def close_enough(actual: QColor, target: str, tol: int = 10) -> bool:
    """圆角/抗锯齿会让取样点与目标色有几个色阶偏差，按通道容差判断。"""
    t = QColor(target)
    return (abs(actual.red() - t.red()) <= tol
            and abs(actual.green() - t.green()) <= tol
            and abs(actual.blue() - t.blue()) <= tol)


def main() -> int:
    style = appmod.STYLE
    stale = [c for c in STALE if c in style]
    if stale:
        raise SystemExit(f"app.STYLE 里残留旧主题色：{stale}")

    app = QApplication([])
    app.setStyle("Fusion")
    appmod.configure_font(app)
    app.setStyleSheet(style)

    prod = Path(os.environ.get("LOCALAPPDATA", "")) / "体检中心台账" / "ledger.db"
    tmp = Path(tempfile.mkdtemp()) / "preview.db"
    if prod.exists():
        shutil.copy2(prod, tmp)  # 只读复制，生产库不动
        print(f"用生产库副本：{prod}")
    else:
        print("没找到生产库，用空库预览")
    db = Database(tmp)

    win = MainWindow(db, {"id": 1, "name": "李刻勤", "is_admin": True})
    win.resize(1420, 900)
    win.show()
    for _ in range(4):
        app.processEvents()

    OUT.mkdir(parents=True, exist_ok=True)

    # 登录页单独截一张：它是用户打开软件看到的第一屏，样式没跟上最显眼
    login = LoginDialog(db)
    login.show()
    for _ in range(4):
        app.processEvents()
    path = OUT / "00-登录页.png"
    login_image = login.grab().toImage()
    login_image.save(str(path))
    print(f"  00-登录页.png  {path.stat().st_size:,} bytes")
    login_bg = login_image.pixelColor(2, 2)
    login_brand = login_image.pixelColor(20, login_image.height() // 2)
    login.close()

    for i, name in enumerate(PAGES):
        win.nav.setCurrentIndex(i)
        for _ in range(4):
            app.processEvents()
        path = OUT / f"{name}.png"
        win.grab().save(str(path))
        print(f"  {name}.png  {path.stat().st_size:,} bytes")

    print("\n—— 取样自检 ——")
    failures = []

    # 1) 侧栏必须是深藏蓝（产品代码里的 setObjectName 是否真的生效）
    px = win.nav.menu.grab().toImage().pixelColor(6, 6)
    ok = close_enough(px, "#16283F")
    print(f"侧栏底色          {px.name()}  期望 #16283F  {'OK' if ok else '不符'}")
    if not ok:
        failures.append("侧栏底色")

    # 1b) 登录页：对话框底必须是冷纸白，左侧品牌区必须是深藏蓝
    ok = close_enough(login_bg, "#F3F6FA")
    print(f"登录框背景        {login_bg.name()}  期望 #F3F6FA  {'OK' if ok else '不符'}")
    if not ok:
        failures.append("登录框背景")
    ok = close_enough(login_brand, "#16283F")
    print(f"登录页品牌区      {login_brand.name()}  期望 #16283F  {'OK' if ok else '不符'}")
    if not ok:
        failures.append("登录页品牌区")

    # 2) 卡片投影必须是藏蓝墨色，不能还是紫罗兰 (92,76,196)
    for card in win.findChildren(type(win.nav.menu), "card")[:1]:
        effect = card.graphicsEffect()
        if isinstance(effect, QGraphicsDropShadowEffect):
            c = effect.color()
            ok = (c.red(), c.green(), c.blue()) == (22, 40, 63)
            print(f"卡片投影色        ({c.red()},{c.green()},{c.blue()})  期望 (22,40,63)  {'OK' if ok else '不符'}")
            if not ok:
                failures.append("卡片投影色")

    # 3) 单位补全弹窗（独立顶层窗口，单独上色）
    popup_sheet = win._unit_completer.popup().styleSheet()
    popup_stale = [c for c in STALE if c in popup_sheet]
    print(f"补全弹窗旧色残留  {popup_stale or '无'}")
    if popup_stale:
        failures.append("补全弹窗旧色")

    # 4) 主按钮应是藏蓝实底
    primary = win.findChildren(QPushButton, "primaryButton")
    if primary:
        img = primary[0].grab().toImage()
        # v2 把按钮加高后，正中心会落在文字的抗锯齿像素上（取到文字与底色混合的
        # 浅蓝灰），不能代表按钮底色。取左侧内边距处的纯色区域。
        p = img.pixelColor(6, img.height() // 2)
        ok = close_enough(p, "#26578B", tol=14)
        print(f"主按钮底色        {p.name()}  期望 #26578B  {'OK' if ok else '不符'}")
        if not ok:
            failures.append("主按钮底色")

    print(f"\n结论：{'全部通过' if not failures else '不通过 -> ' + '、'.join(failures)}")
    win.close()
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
