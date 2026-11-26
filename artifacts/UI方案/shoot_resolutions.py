# -*- coding: utf-8 -*-
"""三档分辨率的实机截图：验证换皮后在最小窗口到 1080p 下都不挤。

窗口最小宽 1240（左侧菜单占 212px），所以 1366 那档要按"可用区"算：
1366×768 去掉任务栏与标题栏后约 1366×693，才是软件真正能用的高度。

    python shoot_resolutions.py

输出到 `方案B-藏蓝/分辨率实测/`。生产库只复制不写入。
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

from PySide6.QtWidgets import QApplication  # noqa: E402

import app as appmod  # noqa: E402
from ledger.database import Database  # noqa: E402
from ledger.main_window import MainWindow  # noqa: E402

OUT = Path(__file__).parent / "方案B-藏蓝" / "分辨率实测"

# (标签, 宽, 高, 截哪几页)
CASES = [
    ("1366x693-登记", 1366, 693, 0),
    ("1366x693-统计", 1366, 693, 2),
    ("1600x900-登记", 1600, 900, 0),
    ("1920x1040-登记", 1920, 1040, 0),
    ("1920x1040-统计", 1920, 1040, 2),
]


def main() -> int:
    app = QApplication([])
    app.setStyle("Fusion")
    appmod.configure_font(app)
    app.setStyleSheet(appmod.STYLE)

    prod = Path(os.environ.get("LOCALAPPDATA", "")) / "体检中心台账" / "ledger.db"
    tmp = Path(tempfile.mkdtemp()) / "res.db"
    if prod.exists():
        shutil.copy2(prod, tmp)
    db = Database(tmp)

    win = MainWindow(db, {"id": 1, "name": "李刻勤", "is_admin": True})
    win.show()
    OUT.mkdir(parents=True, exist_ok=True)

    problems = []
    for label, w, h, page in CASES:
        win.resize(w, h)
        win.nav.setCurrentIndex(page)
        for _ in range(5):
            app.processEvents()
        # 窗口被最小尺寸顶住时要报出来，而不是悄悄截一张更大的图
        if (win.width(), win.height()) != (w, h):
            problems.append(f"{label} 实际窗口 {win.width()}x{win.height()}")
        path = OUT / f"{label}.png"
        win.grab().save(str(path))
        print(f"  {label}.png  {path.stat().st_size:,} bytes  (窗口 {win.width()}x{win.height()})")

    print("\n结论：" + ("三档均按请求尺寸渲染" if not problems else "异常 -> " + "、".join(problems)))
    win.close()
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
