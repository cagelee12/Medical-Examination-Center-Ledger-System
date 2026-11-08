# -*- coding: utf-8 -*-
"""由 v2 精修原型派生「青墨账册 / 暖砂账册」两套配色变体。

原则与项目里 gen_variants.py 一致：**结构、控件、文案位置完全不动，只换色板**，
这样并排比较时选的是气质而不是功能。脚本会先自动提取源 HTML 里的全部颜色字面量，
要求映射表 100% 覆盖，任何一个漏网就报错退出——避免出现"换了大半个界面、
角落里还留着藏蓝"的假对比。

    python derive_variants.py

输出：设计稿-青墨.html、设计稿-暖砂.html（与源同目录，自包含无外部依赖）
"""
from __future__ import annotations

import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "设计稿.html"

COMMON_RGBA = {
    "rgba(255,255,255,.10)": "rgba(255,255,255,.10)",
}

TEAL = {
    "#0E1E33": "#06201F", "#0F1B2B": "#102B2A", "#16283F": "#08262A",
    "#16724A": "#16724A", "#1B4368": "#0A5F58", "#26578B": "#0F7B72",
    "#2A3E58": "#224944", "#46586E": "#4A6562", "#5E6C80": "#6B7F7B",
    "#7E94AE": "#7FA39D", "#8FA3B8": "#84A9A2", "#9ABAD6": "#7CC4B9",
    "#A32A22": "#AB2A21", "#A9640A": "#A9640A", "#B7C8DC": "#A8CCC5",
    "#B98E4E": "#0E9384", "#C7D6E7": "#B7D3CD", "#C8D2E0": "#BFD2CD",
    "#CFE0EF": "#CBE3DD", "#D9E5F0": "#CDE7E2", "#E1E7EF": "#E2E9E7",
    "#E4C8C4": "#E8C9C5", "#E7ECF4": "#E4EDEA", "#E8C89A": "#9FE1CB",
    "#E8F5EE": "#E8F5EE", "#EDF1F6": "#E8F0ED", "#EDF3F9": "#EDF7F5",
    "#F3F6FA": "#F4F7F6", "#F6F8FB": "#EFF6F4", "#FBEDEB": "#FBEDEB",
    "#FBF2E1": "#FBF2E1", "#FBFCFE": "#F8FBFA", "#FFFFFF": "#FFFFFF",
    "#fff": "#fff",
    "rgba(185,142,78,.20)": "rgba(14,147,132,.20)",
    "rgba(38,87,139,.12)": "rgba(15,123,114,.12)",
    **COMMON_RGBA,
}

SAND = {
    "#0E1E33": "#3A241C", "#0F1B2B": "#2B1F1A", "#16283F": "#4A2A1F",
    "#16724A": "#16724A", "#1B4368": "#7A4632", "#26578B": "#96573D",
    "#2A3E58": "#6B4A3A", "#46586E": "#7E6B60", "#5E6C80": "#9A867A",
    "#7E94AE": "#B9A093", "#8FA3B8": "#C4A895", "#9ABAD6": "#D8B7A4",
    "#A32A22": "#AB2A21", "#A9640A": "#A9640A", "#B7C8DC": "#D8BFB2",
    "#B98E4E": "#C99A8E", "#C7D6E7": "#EBD9CB", "#C8D2E0": "#DCC9BC",
    "#CFE0EF": "#E8D3C4", "#D9E5F0": "#F0DCCE", "#E1E7EF": "#EDE2D9",
    "#E4C8C4": "#E8C9C5", "#E7ECF4": "#EFE5DC", "#E8C89A": "#E8C4B2",
    "#E8F5EE": "#E8F5EE", "#EDF1F6": "#F3E9E2", "#EDF3F9": "#F9EFE8",
    "#F3F6FA": "#FBF6F2", "#F6F8FB": "#F7F0EA", "#FBEDEB": "#FBEDEB",
    "#FBF2E1": "#FBF2E1", "#FBFCFE": "#FDF9F6", "#FFFFFF": "#FFFFFF",
    "#fff": "#fff",
    "rgba(185,142,78,.20)": "rgba(201,154,142,.20)",
    "rgba(38,87,139,.12)": "rgba(150,87,61,.12)",
    **COMMON_RGBA,
}

TEXT = {
    "青墨": {
        "体检中心台账 · UI 设计稿 v2": "体检中心台账 · UI 设计稿 v2 · 青墨账册",
        "藏蓝账簿 · 精修": "青墨账册 · 精修",
        "v2 精修 · 设计稿": "v2 青墨 · 设计稿",
        "展示「藏蓝账簿精修」的参数效果：<b>不换色</b>": "展示「青墨账册」的参数效果：<b>只换色板，不改结构</b>",
    },
    "暖砂": {
        "体检中心台账 · UI 设计稿 v2": "体检中心台账 · UI 设计稿 v2 · 暖砂账册",
        "藏蓝账簿 · 精修": "暖砂账册 · 精修",
        "v2 精修 · 设计稿": "v2 暖砂 · 设计稿",
        "展示「藏蓝账簿精修」的参数效果：<b>不换色</b>": "展示「暖砂账册」的参数效果：<b>只换色板与标题字族，不改结构</b>",
    },
}

EXTRA_CSS = {
    "青墨": "",
    "暖砂": (
        "h1,h2,h3,.num.strong{font-family:\"Songti SC\",\"SimSun\",\"STSong\",serif;}\n"
        "th{background:transparent;border-bottom:1.5px solid #C99A8E;}\n"
        ".card{border-color:#F3E9E2;}\n"
    ),
}

NAVY_MARKERS = ("#26578B", "#16283F", "#B98E4E")


def extract_colors(html: str) -> set[str]:
    """抓出源 HTML 里所有颜色字面量（6/3 位 HEX 与 rgba），作为覆盖率检查基准。"""
    return (set(re.findall(r"#[0-9A-Fa-f]{6}\b", html))
            | set(re.findall(r"#[0-9A-Fa-f]{3}\b", html))
            | set(re.findall(r"rgba\([^)]*\)", html)))


def derive(name: str, mapping: dict[str, str], source: str, colors: set[str]) -> tuple[str, int]:
    """生成一份变体；返回 (HTML 文本, 字节数)。漏映射直接抛错。"""
    missing = sorted(c for c in colors if c not in mapping)
    if missing:
        raise ValueError(f"{name} 映射未覆盖：{missing}")
    out = source
    for old in sorted(mapping, key=len, reverse=True):
        out = out.replace(old, mapping[old])
    for old, new in TEXT[name].items():
        out = out.replace(old, new)
    if EXTRA_CSS[name]:
        out = out.replace("</style>", EXTRA_CSS[name] + "</style>", 1)
    leftover = [c for c in NAVY_MARKERS if c in out]
    if leftover:
        raise ValueError(f"{name} 仍残留藏蓝标志色：{leftover}")
    return out, len(out.encode("utf-8"))


def main() -> int:
    source = SRC.read_text(encoding="utf-8")
    colors = extract_colors(source)
    print(f"源 HTML 颜色字面量 {len(colors)} 个")
    for name, mapping, filename in (
        ("青墨", TEAL, "设计稿-青墨.html"),
        ("暖砂", SAND, "设计稿-暖砂.html"),
    ):
        html, size = derive(name, mapping, source, colors)
        target = HERE / filename
        target.write_text(html, encoding="utf-8")
        print(f"  {filename}  {size:,} bytes  覆盖 {len(colors)}/{len(colors)} 色")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
