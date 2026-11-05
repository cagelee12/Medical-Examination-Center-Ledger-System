# -*- coding: utf-8 -*-
"""离屏 UI 预览渲染器：按分辨率/缩放档位批量出图，供样式与适配评估。

只读用途：不修改 app.py 与 ledger/ 下任何产品代码；
方案 A 的样式以「补丁串」形式在运行时追加，脚本结束即失效。
数据库使用测试库副本，绝不写生产库。

用法：
    python tools/render_preview.py --style planA --scale 1
    python tools/render_preview.py --style current --scale 1.25
"""
import argparse
import json
import os
import shutil
import sys
import time
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# ---------- 方案 A：Linear 式冷静极简（补丁，叠加在现有 STYLE 之后） ----------
STYLE_PLAN_A = """
/* ===== 方案A：Linear 式冷静极简 ===== */
QWidget { font-family: "Microsoft YaHei", "微软雅黑"; font-size: 13px; color: #101828; }
QMainWindow, QTabWidget, QWidget#centralwidget { background: #FFFFFF; }
QLabel { background: transparent; }
QLabel#appTitle { font-size: 23px; font-weight: 700; color: #0C111D; }
QLabel#subtitle { color: #667085; font-size: 12px; }
QLabel#badge { background: #EEF2FF; color: #3538CD; border: 1px solid #C7D7FE; border-radius: 12px; padding: 5px 10px; font-weight: 600; }
QLabel#sectionTitle { font-size: 15px; font-weight: 700; color: #0C111D; }
QLabel#amountPreview { color: #3538CD; font-weight: 700; min-width: 145px; }
QLabel#totalAmount { font-size: 20px; font-weight: 700; color: #C2410C; }
QLabel#summaryLabel { font-size: 13px; font-weight: 600; color: #344054; }
QLabel#autosaveLabel { color: #027A48; font-weight: 600; padding-left: 16px; }
QFrame#card { background: #FFFFFF; border: 1px solid #E4E7EC; border-radius: 8px; }
QTabWidget::pane { border: 0; border-top: 1px solid #E4E7EC; background: transparent; }
QTabBar::tab { background: transparent; color: #667085; padding: 10px 18px; margin-right: 2px;
               border: 0; border-bottom: 2px solid transparent; font-weight: 600; }
QTabBar::tab:selected { background: transparent; color: #3538CD; border-bottom: 2px solid #3538CD; }
QTabBar::tab:hover { color: #101828; }
QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox { background: #FFFFFF; border: 1px solid #D0D5DD;
    border-radius: 6px; padding: 5px 9px; min-height: 20px; selection-background-color: #3538CD; }
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid #3538CD; }
QPushButton { background: #FFFFFF; border: 1px solid #D0D5DD; border-radius: 6px; padding: 7px 14px;
              min-height: 20px; font-weight: 600; color: #344054; }
QPushButton:hover { background: #F9FAFB; border-color: #98A2B3; }
QPushButton#primaryButton { background: #3538CD; color: #FFFFFF; border: 1px solid #3538CD; }
QPushButton#primaryButton:hover { background: #2D31C6; }
QPushButton#dangerButton { color: #B42318; border-color: #FDA29B; }
QPushButton#dangerButton:hover { background: #FEF3F2; }
QTableWidget { background: #FFFFFF; alternate-background-color: #F9FAFB; border: 1px solid #E4E7EC;
    border-radius: 8px; gridline-color: #EAECF0; selection-background-color: #EEF2FF; selection-color: #101828; }
QHeaderView::section { background: #F9FAFB; color: #475467; border: 0; border-right: 1px solid #EAECF0;
    border-bottom: 1px solid #EAECF0; padding: 7px 6px; font-weight: 600; }
QTableCornerButton::section { background: #F9FAFB; border: 0; }
QStatusBar { background: #FFFFFF; color: #667085; border-top: 1px solid #E4E7EC; }
QScrollBar:vertical { background: #FFFFFF; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #D0D5DD; border-radius: 5px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""

# ---------- 方案 B：柔和医疗蓝绿 ----------
# 设计取向：保留现有界面的字号/留白/页签节奏（用户认可），只换配色体系与细节，
# 并给卡片加真实投影（QGraphicsDropShadowEffect，需主程序落地约 3 行代码）。
STYLE_PLAN_B = """
/* ===== 方案B：柔和医疗蓝绿 ===== */
QWidget { font-family: "Microsoft YaHei", "微软雅黑"; font-size: 14px; color: #123B3A; }
QMainWindow, QTabWidget, QWidget#centralwidget { background: #F2F7F7; }
QLabel { background: transparent; }
QLabel#appTitle { font-size: 26px; font-weight: 700; color: #0B3B37; }
QLabel#subtitle { color: #5C7A78; font-size: 13px; }
QLabel#badge { background: #DFF5F1; color: #0B6B60; border: 1px solid #B9E5DD; border-radius: 14px; padding: 6px 12px; font-weight: 600; }
QLabel#sectionTitle { font-size: 17px; font-weight: 700; color: #0E5C54; }
QLabel#amountPreview { color: #0B6B60; font-weight: 700; min-width: 145px; }
QLabel#totalAmount { font-size: 23px; font-weight: 700; color: #B45309; }
QLabel#summaryLabel { font-size: 15px; font-weight: 600; color: #14514A; }
QLabel#autosaveLabel { color: #0B6B60; font-weight: 700; padding-left: 16px; }
QFrame#card { background: #FFFFFF; border: 1px solid #DCEBE7; border-radius: 12px; }
QTabWidget::pane { border: 0; background: transparent; }
QTabBar::tab { background: #E3EFEC; color: #3E6B66; padding: 11px 24px; margin-right: 6px;
               border-top-left-radius: 8px; border-top-right-radius: 8px; font-weight: 600; }
QTabBar::tab:selected { background: #FFFFFF; color: #0B6B60; border-bottom: 2px solid #0E9384; }
QTabBar::tab:hover { background: #EEF7F5; }
QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox { background: #FFFFFF; border: 1px solid #CFE3DE;
    border-radius: 8px; padding: 6px 10px; min-height: 22px; selection-background-color: #0E9384; }
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid #0E9384; }
QPushButton { background: #FFFFFF; border: 1px solid #C6DFD9; border-radius: 8px; padding: 8px 16px;
              min-height: 22px; font-weight: 600; color: #14514A; }
QPushButton:hover { background: #EAF7F4; border-color: #7FBDB1; }
QPushButton#primaryButton { background: #0E9384; color: #FFFFFF; border: 1px solid #0E9384; }
QPushButton#primaryButton:hover { background: #0B7A6E; }
QPushButton#dangerButton { color: #B42318; border-color: #F1B8B2; }
QPushButton#dangerButton:hover { background: #FEF3F2; }
QTableWidget { background: #FFFFFF; alternate-background-color: #F7FBFA; border: 1px solid #DCEBE7;
    border-radius: 8px; gridline-color: #E6F1EE; selection-background-color: #D5F0EA; selection-color: #0B3B37; }
QHeaderView::section { background: #E6F3F0; color: #0E5C54; border: 0; border-right: 1px solid #D3E7E2;
    border-bottom: 1px solid #D3E7E2; padding: 9px 6px; font-weight: 700; }
QTableCornerButton::section { background: #E6F3F0; border: 0; }
QStatusBar { background: #E8F2F0; color: #5C7A78; }
QScrollBar:vertical { background: #F2F7F7; width: 11px; margin: 0; }
QScrollBar::handle:vertical { background: #A9CFC8; border-radius: 5px; min-height: 25px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""
# ---------- 方案 C：玻璃拟态（Qt 近似实现） ----------
# Qt QSS 无 backdrop-filter/背景模糊，用「平滑渐变底色 + 半透明面板 + 高光描边 + 投影」近似。
# 背景为平滑渐变而非杂乱内容，观感接近真实毛玻璃；内容区刻意保持较高不透明度以保可读性。
STYLE_PLAN_C = """
/* ===== 方案C：玻璃拟态（Qt 近似） ===== */
QWidget { font-family: "Microsoft YaHei", "微软雅黑"; font-size: 14px; color: #0F2744; }
QMainWindow, QTabWidget, QWidget#centralwidget {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #E6F0FD, stop:0.45 #EAF8F4, stop:1 #F1EDFB); }
QLabel { background: transparent; }
QLabel#appTitle { font-size: 26px; font-weight: 700; color: #0B2545; }
QLabel#subtitle { color: #4A6285; font-size: 13px; }
QLabel#badge { background: rgba(255,255,255,184); color: #1B5FA8; border: 1px solid rgba(255,255,255,230);
    border-radius: 14px; padding: 6px 12px; font-weight: 600; }
QLabel#sectionTitle { font-size: 17px; font-weight: 700; color: #123A63; }
QLabel#amountPreview { color: #1B5FA8; font-weight: 700; min-width: 145px; }
QLabel#totalAmount { font-size: 23px; font-weight: 700; color: #B45309; }
QLabel#summaryLabel { font-size: 15px; font-weight: 600; color: #123A63; }
QLabel#autosaveLabel { color: #0B7A5F; font-weight: 700; padding-left: 16px; }
QFrame#card { background: rgba(255,255,255,158); border: 1px solid rgba(255,255,255,217); border-radius: 14px; }
QTabWidget::pane { border: 0; background: transparent; }
QTabBar::tab { background: rgba(255,255,255,107); color: #3B5A80; padding: 11px 24px; margin-right: 6px;
    border: 1px solid rgba(255,255,255,140); border-bottom: 0; font-weight: 600;
    border-top-left-radius: 10px; border-top-right-radius: 10px; }
QTabBar::tab:selected { background: rgba(255,255,255,224); color: #1B5FA8; }
QTabBar::tab:hover { background: rgba(255,255,255,163); }
QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox { background: rgba(255,255,255,199);
    border: 1px solid rgba(255,255,255,242); border-radius: 9px; padding: 6px 10px; min-height: 22px;
    selection-background-color: #2E6FDF; }
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid #2E6FDF; }
QPushButton { background: rgba(255,255,255,184); border: 1px solid rgba(255,255,255,242); border-radius: 9px;
    padding: 8px 16px; min-height: 22px; font-weight: 600; color: #1E3E68; }
QPushButton:hover { background: rgba(255,255,255,235); }
QPushButton#primaryButton { background: #2E6FDF; color: #FFFFFF; border: 1px solid #2E6FDF; }
QPushButton#primaryButton:hover { background: #245BC0; }
QPushButton#dangerButton { color: #B42318; border-color: #F1B8B2; }
QPushButton#dangerButton:hover { background: #FEF3F2; }
QTableWidget { background: rgba(255,255,255,199); alternate-background-color: rgba(255,255,255,148);
    border: 1px solid rgba(255,255,255,230); border-radius: 12px; gridline-color: rgba(120,150,190,71);
    selection-background-color: rgba(46,111,223,56); selection-color: #0B2545; }
QHeaderView::section { background: rgba(255,255,255,158); color: #1B5FA8; border: 0;
    border-right: 1px solid rgba(150,180,215,89); border-bottom: 1px solid rgba(150,180,215,115);
    padding: 9px 6px; font-weight: 700; }
QTableCornerButton::section { background: rgba(255,255,255,158); border: 0; }
QStatusBar { background: rgba(255,255,255,128); color: #4A6285; }
QScrollBar:vertical { background: rgba(255,255,255,89); width: 11px; margin: 0; }
QScrollBar::handle:vertical { background: rgba(120,150,190,140); border-radius: 5px; min-height: 25px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""
# ---------- 方案 D：紫罗兰数据看板风（参考用户提供的 uishijie 截图） ----------
# 参考作品「后台系统数据统计界面」：极浅蓝紫底 + 白色大圆角卡片 + 柔和投影 +
# 紫罗兰强调色 + 深靛蓝大数字 + 彩色图标芯片。字号/留白节奏与现状一致。
STYLE_PLAN_D = """
/* ===== 方案D：紫罗兰数据看板风 ===== */
QWidget { font-family: "Microsoft YaHei", "微软雅黑"; font-size: 14px; color: #2B2A5E; }
QMainWindow, QTabWidget, QWidget#centralwidget { background: #F4F5FB; }
QLabel { background: transparent; }
QLabel#appTitle { font-size: 26px; font-weight: 700; color: #23235C; }
QLabel#subtitle { color: #6B6E92; font-size: 13px; }
QLabel#badge { background: #EFEAFE; color: #6D4AFF; border: 1px solid #DDD2FC; border-radius: 14px; padding: 6px 12px; font-weight: 600; }
QLabel#sectionTitle { font-size: 17px; font-weight: 700; color: #2B2A5E; }
QLabel#amountPreview { color: #6D4AFF; font-weight: 700; min-width: 145px; }
QLabel#totalAmount { font-size: 23px; font-weight: 700; color: #3D3A8F; }
QLabel#summaryLabel { font-size: 15px; font-weight: 600; color: #3B3D6E; }
QLabel#autosaveLabel { color: #7A5AF8; font-weight: 700; padding-left: 16px; }
QFrame#card { background: #FFFFFF; border: 1px solid #E9EAF5; border-radius: 14px; }
QTabWidget::pane { border: 0; background: transparent; }
QTabBar::tab { background: transparent; color: #6B6E92; padding: 11px 22px; margin-right: 4px;
               border: 0; border-bottom: 3px solid transparent; font-weight: 600;
               border-top-left-radius: 8px; border-top-right-radius: 8px; }
QTabBar::tab:selected { color: #7C5CFC; border-bottom: 3px solid #7C5CFC; }
QTabBar::tab:hover { color: #2B2A5E; }
QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox { background: #FFFFFF; border: 1px solid #DDDFEF;
    border-radius: 8px; padding: 6px 10px; min-height: 22px; selection-background-color: #7C5CFC; }
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid #7C5CFC; }
QPushButton { background: #FFFFFF; border: 1px solid #D8DBEC; border-radius: 8px; padding: 8px 16px;
              min-height: 22px; font-weight: 600; color: #3B3D6E; }
QPushButton:hover { background: #F4F4FC; border-color: #B4B7DB; }
QPushButton#primaryButton { background: #7C5CFC; color: #FFFFFF; border: 1px solid #7C5CFC; }
QPushButton#primaryButton:hover { background: #6A4BEA; }
QPushButton#dangerButton { color: #B42318; border-color: #F1B8B2; }
QPushButton#dangerButton:hover { background: #FEF3F2; }
QTableWidget { background: #FFFFFF; alternate-background-color: #FAFAFE; border: 1px solid #E9EAF5;
    border-radius: 10px; gridline-color: #ECEDF6; selection-background-color: #ECE7FE; selection-color: #2B2A5E; }
QHeaderView::section { background: #F5F5FC; color: #55577F; border: 0; border-right: 1px solid #ECEDF6;
    border-bottom: 1px solid #ECEDF6; padding: 9px 6px; font-weight: 700; }
QTableCornerButton::section { background: #F5F5FC; border: 0; }
QStatusBar { background: #F1F2FA; color: #6B6E92; }
QScrollBar:vertical { background: #F4F5FB; width: 11px; margin: 0; }
QScrollBar::handle:vertical { background: #C6C8E0; border-radius: 5px; min-height: 25px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""
# (目录名, 逻辑可用宽, 逻辑可用高)  可用高 = 屏幕高 - 任务栏40 - 标题栏35
CONFIGS = {
    "1": [
        ("1366x768-100", 1350, 693),
        ("1920x1080-100", 1904, 1005),
    ],
    "1.25": [("1920x1080-125", 1520, 789)],
    "1.5": [("2560x1440-150", 1691, 885)],
}

CONFIG_LABEL = {
    "1366x768-100": "1366×768 @100%（老款台式机）",
    "1920x1080-100": "1920×1080 @100%（当前主力 1080p）",
    "1920x1080-125": "1920×1080 @125%（Win 常见推荐缩放）",
    "2560x1440-150": "2560×1440 @150%（2K 27 寸）",
}

PAGES = [
    (0, "entry", "台账登记"),
    (1, "query", "记录查询"),
    (2, "stats", "统计"),
    (3, "price", "价格与项目设置"),
]


def build_app(style: str):
    from PySide6.QtWidgets import QApplication

    from app import STYLE, configure_font

    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    configure_font(app)
    # live = 产品当前样式（app.py 的 STYLE 本身即方案B，卡片投影由 make_card 提供）
    sheet = {"current": STYLE, "live": STYLE, "planA": STYLE + STYLE_PLAN_A,
             "planB": STYLE + STYLE_PLAN_B, "planC": STYLE + STYLE_PLAN_C,
             "planD": STYLE + STYLE_PLAN_D}[style]
    app.setStyleSheet(sheet)
    return app


def apply_card_shadows(win, style):
    """卡片投影：Qt QSS 无 box-shadow，需图形效果；玻璃拟态用更柔更大的投影。"""
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QFrame, QGraphicsDropShadowEffect

    if style == "planB":
        blur, dy, rgba = 18, 3, (15, 90, 80, 55)
    elif style == "planD":
        blur, dy, rgba = 24, 5, (92, 76, 196, 42)
    else:  # planC
        blur, dy, rgba = 26, 6, (20, 45, 80, 60)
    count = 0
    for frame in win.findChildren(QFrame, "card"):
        eff = QGraphicsDropShadowEffect(frame)
        eff.setBlurRadius(blur)
        eff.setOffset(0, dy)
        eff.setColor(QColor(*rgba))
        frame.setGraphicsEffect(eff)
        count += 1
    return count


def fill_sample_data(win, app):
    """填充样例数据，避免空表格导致密度/行高看不出来。"""
    try:
        win.unit_edit.setText("示例科技有限公司")
        win.name_edit.setText("张某某")
        for code in ("general", "doppler", "ultrasound"):
            idx = win.item_combo.findData(code)
            if idx >= 0:
                win.item_combo.setCurrentIndex(idx)
                win.add_entry_line()
        win.stats_start.setDate(win.stats_start.date().fromString("2026-08-01", "yyyy-MM-dd"))
        win.stats_end.setDate(win.stats_end.date().fromString("2026-08-31", "yyyy-MM-dd"))
        win.refresh_stats()
    except Exception as exc:  # 出图脚本不应因填数失败中断
        print(f"[warn] 填充样例数据部分失败：{exc}")
    app.processEvents()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--style", choices=["current", "live", "planA", "planB", "planC", "planD"], required=True)
    parser.add_argument("--scale", required=True, choices=list(CONFIGS))
    parser.add_argument("--outdir", default=str(ROOT / "artifacts" / "preview"))
    args = parser.parse_args()

    os.environ["QT_SCALE_FACTOR"] = args.scale
    app = build_app(args.style)

    from PySide6.QtWidgets import QMessageBox

    QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    from ledger.database import Database
    from ledger.main_window import MainWindow

    src_db = ROOT / "artifacts" / "import-test.db"
    assert src_db.exists(), "缺少测试库 artifacts/import-test.db"
    tmp_dir = Path(tempfile.mkdtemp(prefix="preview-"))
    tmp_db = tmp_dir / "preview.db"
    shutil.copy(src_db, tmp_db)

    win = MainWindow(Database(tmp_db), {"id": 1, "name": "李刻勤", "is_admin": True})
    fill_sample_data(win, app)
    if args.style in ("planB", "planC"):
        print(f"[{args.style}] 卡片投影已应用：{apply_card_shadows(win, args.style)} 个卡片")

    outdir = Path(args.outdir)
    manifest = []
    for name, w, h in CONFIGS[args.scale]:
        win.nav.setCurrentIndex(0)  # 整窗截图统一停在"台账登记"，保证各档公平
        app.processEvents()
        win.resize(w, h)
        app.processEvents()
        actual_w, actual_h = win.width(), win.height()
        clamped = (actual_w != w) or (actual_h != h)
        cfg_dir = outdir / args.style / name
        cfg_dir.mkdir(parents=True, exist_ok=True)
        t0 = time.perf_counter()
        win.grab().save(str(cfg_dir / "window.png"))
        for idx, key, label in PAGES:
            win.nav.setCurrentIndex(idx)
            app.processEvents()
            win.nav.currentWidget().grab().save(str(cfg_dir / f"{key}.png"))
        render_s = round(time.perf_counter() - t0, 3)
        manifest.append({
            "style": args.style,
            "config": name,
            "label": CONFIG_LABEL[name],
            "scale": args.scale,
            "requested": [w, h],
            "actual": [actual_w, actual_h],
            "clamped": clamped,
            "render_s": render_s,
        })
        print(f"[{args.style}] {name}: 请求 {w}x{h} → 实际 {actual_w}x{actual_h}"
              f"{'（触发最小尺寸约束）' if clamped else ''}")

    mpath = outdir / f"manifest-{args.style}-{args.scale}.json"
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    win.close()
    shutil.rmtree(tmp_dir, ignore_errors=True)
    print("出图完成：", outdir / args.style)


if __name__ == "__main__":
    main()
