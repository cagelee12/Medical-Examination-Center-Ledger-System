# -*- coding: utf-8 -*-
"""
从「设计稿.html（方案 A 青墨账册）」派生出两套配色变体：

  方案B-藏蓝/设计稿.html    —— Navy Ledger，藏蓝 + 铜金
  方案D-暖砂/设计稿.html    —— Warm Sand，暖米 + 陶褐（面向女性操作员的柔化方向）

做法：全文色值集合精确映射（未定义色值直接报错，保证 100% 覆盖），
     再叠加少量文案替换与 CSS 覆盖。不改动任何软件源码。

    python gen_variants.py
"""
from __future__ import annotations

import pathlib
import re
import sys

HERE = pathlib.Path(__file__).parent
SRC = HERE / "设计稿.html"

# ---------------------------------------------------------------- 色值映射

# 方案 B · 藏蓝账簿：藏蓝承载结构，铜金做唯一点缀，状态色不变
B_HEX = {
    "#08262A": "#16283F",  # ink-900 侧栏 / 强数字
    "#0A5F57": "#1B4368",  # pri-700
    "#0B2B2E": "#0E1E33",  # devtoolbar
    "#0D3438": "#1C3251",  # ink-800
    "#0E9384": "#3A78AE",  # pri-500 图表 / 强调
    "#0F1F1D": "#0F1B2B",  # t1
    "#0F7B72": "#26578B",  # pri-600 主按钮
    "#123B3E": "#17304C",  # devtoolbar hover
    "#12A594": "#B98E4E",  # 强调 → 铜金
    "#14454A": "#24405F",  # ink-700
    "#16724A": "#1B6B4A",  # green
    "#1E5C8A": "#2A7C8C",  # 禾连蓝 → 石板青（避开藏蓝主色）
    "#223C39": "#22344B",  # 按钮文字
    "#2C4E50": "#2A3E58",
    "#4B5F5C": "#46586E",  # t2
    "#5B4B9E": "#6B5A96",  # violet
    "#5B6E6B": "#586B80",
    "#5C7270": "#5C7186",
    "#5F8480": "#7E96B0",
    "#6E8F8B": "#7E94AE",  # 侧栏辅助字（深底上需 ≥4.5）
    "#6FD8C8": "#D8B77E",  # 铜金数字
    "#7C8F8B": "#5E6C80",  # t3（纸底 4.33→修正后达标）
    "#7E918E": "#7E8FA4",
    "#7FA09C": "#7C93AB",
    "#7FB8B0": "#7E93AD",
    "#7FC9BE": "#9ABAD6",  # pri-300
    "#8A5508": "#8A5A12",
    "#8FB0AB": "#8FA3B8",
    "#8FB8B3": "#93A6BD",
    "#9DAEAB": "#98A7B8",
    "#9FBAB6": "#93A6BD",
    "#9FC4BE": "#9FB8CF",
    "#A7C4BF": "#A7BDD4",
    "#A9640A": "#A56B15",
    "#AB2A21": "#A32A22",
    "#B7C6C3": "#B9C6D6",
    "#CBD7D4": "#C8D2E0",
    "#CFE0DD": "#C7D6E7",
    "#CFE7DA": "#CFE7DA",
    "#CFE7E2": "#CFE0EF",
    "#D3E3EF": "#CFE5EA",
    "#D8EDE9": "#D9E5F0",
    "#DEDAEF": "#DFDAEF",
    "#E2E9E7": "#E1E7EF",
    "#E8C6C2": "#E4C8C4",
    "#E9EEED": "#E7ECF4",
    "#E9F6EF": "#E8F5EE",
    "#EBF3F9": "#EBF2F9",
    "#EDF2F1": "#EDF1F6",
    "#EDF7F5": "#EDF3F9",
    "#EED2CE": "#EED2CE",
    "#F0DFC2": "#F0DFC0",
    "#F0EEF9": "#F1EFF8",
    "#F1F5F4": "#F0F4F9",
    "#F1F8F6": "#EEF4FA",
    "#F3F6F5": "#F3F6FA",
    "#F4F7F6": "#F3F6FA",
    "#F6FAF9": "#F6F9FD",
    "#F7FAF9": "#F6F8FB",
    "#F8FBFA": "#F8FBFD",
    "#FAFCFB": "#FAFCFE",
    "#FBEDEB": "#FBEDEB",
    "#FBFDFC": "#FBFCFE",
    "#FCF3E3": "#FBF2E1",
    "#FEF7F6": "#FEF8F8",
    "#FFFFFF": "#FFFFFF",
}

B_RGBA = {
    "rgba(10,40,38,.05)": "rgba(12,28,48,.05)",
    "rgba(10,40,38,.45)": "rgba(12,28,48,.45)",
    "rgba(15,123,114,.13)": "rgba(38,87,139,.13)",
    "rgba(18,165,148,.15)": "rgba(185,142,78,.15)",
    "rgba(18,165,148,.18)": "rgba(185,142,78,.18)",
    "rgba(18,165,148,.35)": "rgba(185,142,78,.35)",
    "rgba(8,38,42,.08)": "rgba(16,36,58,.08)",
    "rgba(8,38,42,.10)": "rgba(16,36,58,.10)",
    "rgba(8,38,42,.45)": "rgba(16,36,58,.45)",
    "rgba(8,38,42,.55)": "rgba(16,36,58,.55)",
    "rgba(8,38,42,.6)": "rgba(16,36,58,.6)",
    "rgba(255,255,255,.04)": "rgba(255,255,255,.04)",
    "rgba(255,255,255,.07)": "rgba(255,255,255,.07)",
}

# 方案 D · 暖砂账册：暖中性 + 陶褐主色 + 干枯玫瑰点缀
D_HEX = {
    "#08262A": "#43302A",
    "#0A5F57": "#7A4632",
    "#0B2B2E": "#3A2A24",
    "#0D3438": "#4E3A32",
    "#0E9384": "#B07355",
    "#0F1F1D": "#2B1F1A",
    "#0F7B72": "#96573D",
    "#123B3E": "#4A362E",
    "#12A594": "#C99A8E",
    "#14454A": "#5C453B",
    "#16724A": "#2F6B4F",
    "#1E5C8A": "#3D6288",
    "#223C39": "#3A2B24",
    "#2C4E50": "#57443B",
    "#4B5F5C": "#5E4C43",
    "#5B4B9E": "#6B5480",
    "#5B6E6B": "#6B564C",
    "#5C7270": "#6B584D",
    "#5F8480": "#B8A49A",
    "#6E8F8B": "#B29C90",
    "#6FD8C8": "#E8C4B2",
    "#7C8F8B": "#7E6B60",
    "#7E918E": "#97837A",
    "#7FA09C": "#97837A",
    "#7FB8B0": "#9C8880",
    "#7FC9BE": "#DCB9A6",
    "#8A5508": "#8A5A12",
    "#8FB0AB": "#A8968C",
    "#8FB8B3": "#C4AA9E",
    "#9DAEAB": "#A6928A",
    "#9FBAB6": "#B39C92",
    "#9FC4BE": "#C9B5AA",
    "#A7C4BF": "#C4AFA5",
    "#A9640A": "#A56B15",
    "#AB2A21": "#B3261E",
    "#B7C6C3": "#D6C2B5",
    "#CBD7D4": "#DCC9BC",
    "#CFE0DD": "#DCCFC7",
    "#CFE7DA": "#CFE5D9",
    "#CFE7E2": "#EBD5C8",
    "#D3E3EF": "#D8E2EE",
    "#D8EDE9": "#F0DCD1",
    "#DEDAEF": "#DFDAEF",
    "#E2E9E7": "#EDE2D9",
    "#E8C6C2": "#E9CEC8",
    "#E9EEED": "#F2EAE3",
    "#E9F6EF": "#E9F4EE",
    "#EBF3F9": "#EDF2F8",
    "#EDF2F1": "#F5EDE7",
    "#EDF7F5": "#F9EFE9",
    "#EED2CE": "#F0D5D1",
    "#F0DFC2": "#F0DFC2",
    "#F0EEF9": "#F3EFF7",
    "#F1F5F4": "#F6EEE8",
    "#F1F8F6": "#FBF0EA",
    "#F3F6F5": "#F7F1EC",
    "#F4F7F6": "#FBF6F2",
    "#F6FAF9": "#FBF6F3",
    "#F7FAF9": "#FAF4EF",
    "#F8FBFA": "#FCF7F3",
    "#FAFCFB": "#FDFAF7",
    "#FBEDEB": "#FBEDEA",
    "#FBFDFC": "#FDFAF7",
    "#FCF3E3": "#FBF2E2",
    "#FEF7F6": "#FEF8F6",
    "#FFFFFF": "#FFFFFF",
}

D_RGBA = {
    "rgba(10,40,38,.05)": "rgba(67,48,42,.05)",
    "rgba(10,40,38,.45)": "rgba(67,48,42,.45)",
    "rgba(15,123,114,.13)": "rgba(150,87,61,.13)",
    "rgba(18,165,148,.15)": "rgba(201,154,142,.17)",
    "rgba(18,165,148,.18)": "rgba(201,154,142,.20)",
    "rgba(18,165,148,.35)": "rgba(201,154,142,.38)",
    "rgba(8,38,42,.08)": "rgba(67,48,42,.09)",
    "rgba(8,38,42,.10)": "rgba(67,48,42,.10)",
    "rgba(8,38,42,.45)": "rgba(67,48,42,.45)",
    "rgba(8,38,42,.55)": "rgba(67,48,42,.55)",
    "rgba(8,38,42,.6)": "rgba(67,48,42,.6)",
    "rgba(255,255,255,.04)": "rgba(255,255,255,.04)",
    "rgba(255,255,255,.07)": "rgba(255,255,255,.07)",
}

# ---------------------------------------------------------------- 文案替换

B_TEXT = [
    ("方案 A 青墨账册", "方案 B 藏蓝账簿"),
    ("青墨账册 · 医疗青 + 账本墨", "藏蓝账簿 · 藏蓝 + 铜金"),
    ("墨底 Ink 900", "藏蓝 Ink 900"),
    ("主色 Teal 600", "主色 Navy 600"),
    ("亮青 Teal 500", "亮蓝 Navy 500"),
    ("青雾 Teal 050", "蓝雾 Navy 050"),
    ("左侧为深墨底色，选中项用青绿左侧竖条标记", "左侧为藏蓝底色，选中项用铜金竖条标记"),
    ("青色只做指示", "藏蓝只做指示"),
    ("才用青，大面积留纸白", "才用藏蓝，大面积留纸白"),
    ("品牌青只表示", "品牌藏蓝只表示"),
]

D_TEXT = [
    ("方案 A 青墨账册", "方案 D 暖砂账册"),
    ("青墨账册 · 医疗青 + 账本墨", "暖砂账册 · 暖米 + 陶褐"),
    ("墨底 Ink 900", "深咖 Ink 900"),
    ("主色 Teal 600", "主色 Clay 600"),
    ("亮青 Teal 500", "亮陶 Clay 500"),
    ("青雾 Teal 050", "暖砂 Sand 050"),
    ("左侧为深墨底色，选中项用青绿左侧竖条标记", "左侧为深咖底色，选中项用干枯玫瑰竖条标记"),
    ("青色只做指示", "陶褐只做指示"),
    ("才用青，大面积留纸白", "才用陶褐，大面积留纸白"),
    ("品牌青只表示", "品牌褐只表示"),
    # 圆角放大后规范页标尺要跟着改，否则图上标注与实际不一致
    ("卡片 14 / 控件 9 / 标签 20", "卡片 16 / 控件 10 / 标签 20"),
    ("合计金额 tabular", "合计金额 衬线"),
    ("border-radius:14px;background:#fff", "border-radius:16px;background:#fff"),
    ("border-radius:9px;background:#fff", "border-radius:10px;background:#fff"),
]

B_CSS = """
/* ===== 方案 B · 藏蓝账簿：覆写 ===== */
:root{ --font-serif:"Source Han Serif SC","Songti SC","SimSun",serif; }
.login-left h1{ font-size:25px; letter-spacing:2.4px; }
.kpi.dark .v{ letter-spacing:.9px; }
"""

D_CSS = """
/* ===== 方案 D · 暖砂账册：柔化覆写 ===== */
:root{
  --r-card:16px; --r-ctl:10px;
  --font-serif:"Source Han Serif SC","Source Han Serif","Songti SC","STSong","SimSun",serif;
}
body{ background:#F2EAE3; }
.card{ border-color:#F3E9E2;
  box-shadow:0 2px 4px rgba(67,48,42,.04), 0 20px 40px -30px rgba(67,48,42,.55); }
.card-head{ padding:14px 18px; }
.card-body{ padding:16px 18px; }
.pagehead h2{ font-family:var(--font-serif); font-size:21px; letter-spacing:1.4px; }
.tbl th{ background:transparent; border-bottom:1.5px solid #E7D6C9; color:#7C675A; }
.tbl td{ height:36px; }
.tbl-lg td{ height:42px; }
.kpi{ padding:16px 18px; }
.kpi .v{ font-family:var(--font-serif); font-size:27px; letter-spacing:.4px; }
.totals .amt{ font-family:var(--font-serif); font-size:26px; letter-spacing:.4px; }
.totals{ background:#FDF9F6; }
.statusbar{ background:#FDFAF7; }
.login-card{ border-radius:22px; }
.login-left h1{ font-family:var(--font-serif); font-size:25px; letter-spacing:2.2px; }
.login-right h2{ font-family:var(--font-serif); font-size:23px; letter-spacing:1px; }
#s0 .type-row .num{ font-family:var(--font-serif); letter-spacing:.6px; }
"""

HEX_RE = re.compile(r"#[0-9A-Fa-f]{6}(?![0-9A-Fa-f])")
RGBA_RE = re.compile(r"rgba\([^)]+\)")


def recolor(html: str, hexmap: dict, rgbamap: dict, name: str) -> str:
    def on_hex(m: re.Match) -> str:
        key = m.group(0).upper()
        if key not in hexmap:
            raise KeyError(f"[{name}] 色值未映射：{key}")
        return hexmap[key]

    def on_rgba(m: re.Match) -> str:
        key = re.sub(r"\s+", "", m.group(0))
        if key not in rgbamap:
            raise KeyError(f"[{name}] rgba 未映射：{m.group(0)}")
        return rgbamap[key]

    html = RGBA_RE.sub(on_rgba, html)
    html = HEX_RE.sub(on_hex, html)
    # 变量名 teal → pri（文案里的 Teal 已在 TEXT 里改过，这里只剩 CSS 变量与 .chip.teal）
    html = html.replace("teal", "pri")
    return html


def build(tag: str, hexmap: dict, rgbamap: dict, texts: list, css: str, title: str) -> pathlib.Path:
    html = SRC.read_text(encoding="utf-8")
    html = recolor(html, hexmap, rgbamap, tag)
    for old, new in texts:
        if old not in html:
            raise KeyError(f"[{tag}] 文案未命中：{old}")
        html = html.replace(old, new)
    html = html.replace("</style>", css + "</style>", 1)
    html = html.replace("体检中心台账 · UI 设计稿", f"体检中心台账 · UI 设计稿 · {title}", 1)

    out = HERE / tag
    (out / "预览图").mkdir(parents=True, exist_ok=True)
    (out / "设计稿.html").write_text(html, encoding="utf-8")

    # 残留自检：A 方案的色值不应再出现（目标与源相同的除外）
    left = [k for k in hexmap if hexmap[k] != k and k in html.upper()]
    if left:
        raise AssertionError(f"[{tag}] 残留色值：{left}")
    for bad in ("青墨", "Teal", "teal", "医疗青"):
        if bad in html:
            raise AssertionError(f"[{tag}] 残留文案：{bad}")
    return out / "设计稿.html"


# ---------------------------------------------------------------- 对比度自检

def _lum(h: str) -> float:
    h = h.lstrip("#")
    ch = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(ch[0]) + 0.7152 * f(ch[1]) + 0.0722 * f(ch[2])


def contrast(a: str, b: str) -> float:
    l1, l2 = sorted([_lum(a), _lum(b)], reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


PAIRS = {
    "方案 B": [
        ("正文 t1 / 白卡", "#0F1B2B", "#FFFFFF", 4.5),
        ("次要 t2 / 白卡", "#46586E", "#FFFFFF", 4.5),
        ("辅助 t3 / 白卡", "#5E6C80", "#FFFFFF", 4.5),
        ("辅助 t3 / 纸底", "#5E6C80", "#F3F6FA", 4.5),
        ("主按钮白字 / Navy600", "#FFFFFF", "#26578B", 4.5),
        ("侧栏未选中 / Ink900", "#93A6BD", "#16283F", 4.5),
        ("侧栏辅助 / Ink900", "#7E94AE", "#16283F", 4.5),
        ("铜金数字 / Ink900", "#D8B77E", "#16283F", 4.5),
        ("待查琥珀 / 琥珀底", "#8A5A12", "#FBF2E1", 4.5),
        ("核对绿 / 绿底", "#1B6B4A", "#E8F5EE", 4.5),
        ("拒收红 / 红底", "#A32A22", "#FBEDEB", 4.5),
        ("主色字 / 主色雾底", "#1B4368", "#EDF3F9", 4.5),
        ("登录页页脚 / Ink900", "#7E96B0", "#16283F", 4.5),
    ],
    "方案 D": [
        ("正文 t1 / 白卡", "#2B1F1A", "#FFFFFF", 4.5),
        ("次要 t2 / 白卡", "#5E4C43", "#FFFFFF", 4.5),
        ("辅助 t3 / 白卡", "#7E6B60", "#FFFFFF", 4.5),
        ("辅助 t3 / 纸底", "#7E6B60", "#FBF6F2", 4.5),
        ("主按钮白字 / Clay600", "#FFFFFF", "#96573D", 4.5),
        ("侧栏未选中 / Ink900", "#B39C92", "#43302A", 4.5),
        ("侧栏辅助 / Ink900", "#B29C90", "#43302A", 4.5),
        ("玫瑰数字 / Ink900", "#E8C4B2", "#43302A", 4.5),
        ("待查琥珀 / 琥珀底", "#8A5A12", "#FBF2E2", 4.5),
        ("核对绿 / 绿底", "#2F6B4F", "#E9F4EE", 4.5),
        ("拒收红 / 红底", "#B3261E", "#FBEDEA", 4.5),
        ("主色字 / 主色雾底", "#7A4632", "#F9EFE9", 4.5),
        ("登录页页脚 / Ink900", "#B8A49A", "#43302A", 4.5),
    ],
}


def main() -> int:
    made = [
        build("方案B-藏蓝", B_HEX, B_RGBA, B_TEXT, B_CSS, "藏蓝账簿"),
        build("方案D-暖砂", D_HEX, D_RGBA, D_TEXT, D_CSS, "暖砂账册"),
    ]
    for p in made:
        print(f"OK  {p.relative_to(HERE)}  {p.stat().st_size:,} bytes")

    print("\n—— WCAG 对比度自检（阈值 4.5:1，正文；大字号 3:1）——")
    bad = 0
    for plan, rows in PAIRS.items():
        print(f"\n{plan}")
        for label, fg, bg, need in rows:
            r = contrast(fg, bg)
            ok = "通过" if r >= need else "不足"
            if r < need:
                bad += 1
            print(f"  {label:22s} {fg} on {bg}  {r:5.2f}:1  {ok}")
    print(f"\n不达标项：{bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
