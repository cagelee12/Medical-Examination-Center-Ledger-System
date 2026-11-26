# -*- coding: utf-8 -*-
"""V2 视觉 token 一致性校验：防止 QSS 与代码里的色值/尺寸和 token 漂移。

为什么不是"完整 QSS 生成器"
--------------------------
app.py 的 STYLE 里有大量结构性规则（登录卡、侧栏、滚动条、伪状态），
把它们全部模板化只会生成一个更难读的副本。真正容易漂移、且 V2 明确规定了数值的，
是「控件尺寸三行」和「代码里 QSS 管不到的常量」。因此本工具：

1. 从 theme.tokens.json **生成**三行控件参数 QSS；
2. 与 app.py 里实际的 STYLE 逐行比对（`--check`，默认）；
3. 可选 `--write` 把这三行写回 app.py（改 token 后一键同步）；
4. 校验 main_window.py 的视觉常量、行高、状态色与 token 一致。

    python tools/build_qss.py --check
    python tools/build_qss.py --write

退出码 0 表示全部一致，1 表示有漂移（CI 可直接用）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKENS = ROOT / "artifacts" / "UI方案" / "v2-藏蓝精修" / "theme.tokens.json"
APP_PY = ROOT / "app.py"
MAIN_PY = ROOT / "ledger" / "main_window.py"


def render_control_rules(t: dict) -> list[str]:
    """由 token 生成三行控件参数 QSS；顺序与 app.py STYLE 中一致。"""
    c = t["color"]
    b = t["component"]["button"]["proposed"]
    i = t["component"]["input"]["proposed"]
    surface = c["neutral"]["surface"]
    line = c["neutral"]["line_strong"]
    primary = c["brand"]["primary_600"]
    return [
        "QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox "
        f"{{ background: {surface}; border: 1px solid {line}; border-radius: 8px; "
        f"padding: {i['padding']}; min-height: {i['min_height']}px; "
        f"selection-background-color: {primary}; }}",
        "QPushButton { background: " + surface + "; border: 1px solid " + line
        + "; border-radius: 8px; padding: " + b["padding"] + "; min-height: "
        + str(b["min_height"]) + "px; font-weight: 600; color: #22344B; }",
        "QPushButton#primaryButton { background: " + primary
        + "; color: #FFFFFF; border: 1px solid " + primary
        + f"; min-height: {t['component']['button']['primary_min_height']}px; }}",
    ]


def check_style(t: dict, app_text: str) -> list[str]:
    """比对生成的三行是否逐字出现在 STYLE 里。"""
    problems = []
    expected = render_control_rules(t)
    for line in expected:
        if line not in app_text:
            problems.append(f"STYLE 缺少或不一致：{line[:90]}...")
    return problems


def check_main(t: dict, main_text: str) -> list[str]:
    """校验 Qt 代码里的常量与行高，QSS 管不到这几项，只能靠代码约束。"""
    problems = []
    c = t["color"]
    expected_consts = {
        "TEXT_DISABLED": c["neutral"]["text_tertiary"],
        "STATUS_PENDING": c["semantic"]["pending_fg"],
        "STATUS_OK": c["semantic"]["ok_fg"],
        "STATUS_DANGER": c["semantic"]["danger_fg"],
        "SURFACE": c["neutral"]["surface"],
        "TEXT_PRIMARY": c["neutral"]["text_primary"],
        "LINE_BADGE": c["neutral"]["line_badge"],
        "HOVER_BG": c["neutral"]["hover_bg"],
        "SELECTED_BG": c["brand"]["primary_050"],
        "PRIMARY_DARK": c["brand"]["primary_700"],
    }
    for name, value in expected_consts.items():
        if f'{name} = "{value}"' not in main_text:
            problems.append(f"main_window.py 常量 {name} 应为 {value}")

    row = t["component"]["table"]["proposed_row_height"]
    if f"TABLE_ROW_HEIGHT = {row}" not in main_text:
        problems.append(f"main_window.py TABLE_ROW_HEIGHT 应为 {row}")
    numeric = re.findall(r"setDefaultSectionSize\((\d+)\)", main_text)
    if numeric:
        problems.append(f"仍有写死行高：{numeric}（应统一引用 TABLE_ROW_HEIGHT）")
    if "MONEY_FONT = QFont(\"Consolas\")" not in main_text:
        problems.append("金额等宽字体缺失：MONEY_FONT")
    return problems


def write_style(t: dict, app_text: str) -> str:
    """把三行控件参数写回 app.py（按行前缀定位，避免整块替换误伤其他规则）。"""
    expected = render_control_rules(t)
    prefixes = (
        "QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox {",
        "QPushButton {",
        "QPushButton#primaryButton {",
    )
    lines = app_text.splitlines(keepends=True)
    for prefix, new_line in zip(prefixes, expected, strict=True):
        for idx, line in enumerate(lines):
            if line.strip().startswith(prefix):
                ending = "\r\n" if line.endswith("\r\n") else "\n"
                lines[idx] = new_line + ending
                break
        else:
            raise ValueError(f"app.py 找不到规则行：{prefix}")
    return "".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="校验/同步 V2 视觉 token 与产品代码")
    parser.add_argument("--check", action="store_true", help="只校验（默认）")
    parser.add_argument("--write", action="store_true", help="按 token 写回三行控件 QSS")
    args = parser.parse_args()

    t = json.loads(TOKENS.read_text(encoding="utf-8"))
    app_text = APP_PY.read_text(encoding="utf-8")
    main_text = MAIN_PY.read_text(encoding="utf-8")

    if args.write:
        APP_PY.write_text(write_style(t, app_text), encoding="utf-8")
        app_text = APP_PY.read_text(encoding="utf-8")
        print("已按 token 写回 app.py 三行控件 QSS")

    problems = check_style(t, app_text) + check_main(t, main_text)
    if problems:
        for p in problems:
            print(f"[漂移] {p}")
        return 1
    print(f"[通过] token 与代码一致：{TOKENS.relative_to(ROOT)}")
    print(f"       控件 3 行、视觉常量 10 项、行高 {t['component']['table']['proposed_row_height']}px 均已核对")
    return 0


if __name__ == "__main__":
    sys.exit(main())
