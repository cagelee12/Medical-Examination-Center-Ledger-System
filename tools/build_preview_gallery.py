# -*- coding: utf-8 -*-
"""汇总 artifacts/preview 下的离屏渲染图为单个 HTML 对比页（纯静态，无依赖）。"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREVIEW = ROOT / "artifacts" / "preview"

CONFIGS = [
    ("1366x768-100", "1366×768 @100%", "老款台式机 / 低分显示器"),
    ("1920x1080-100", "1920×1080 @100%", "当前主力 1080p（你指定的目标档）"),
    ("1920x1080-125", "1920×1080 @125%", "Windows 常见推荐缩放，逻辑分辨率 1536×864"),
    ("2560x1440-150", "2560×1440 @150%", "2K 27 寸主流配置，逻辑分辨率 1707×960"),
]
PAGES = [
    ("entry", "台账登记"),
    ("query", "记录查询"),
    ("stats", "统计"),
    ("price", "价格与项目设置"),
]
STYLES = [("planB", "方案B · 柔和医疗蓝绿（留档）"),
          ("live", "方案D · 紫罗兰数据看板风（已落地定版）")]


def img(path, alt):
    return (f'<figure><figcaption>{alt}</figcaption>'
            f'<img src="{path}" alt="{alt}" loading="lazy"></figure>')


def main():
    manifests = {}
    for m in PREVIEW.glob("manifest-*.json"):
        for item in json.loads(m.read_text(encoding="utf-8")):
            manifests[(item["style"], item["config"])] = item

    parts = ["""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>UI 风格与多分辨率预览对比</title>
<style>
:root { color-scheme: light; }
body { font-family: "Microsoft YaHei", sans-serif; background:#F5F6F8; color:#1A2233; margin:0; padding:28px 32px 60px; }
h1 { font-size:22px; margin:0 0 6px; }
.sub { color:#5B6472; font-size:13px; margin-bottom:20px; }
.note { background:#FFF8E6; border:1px solid #F2D488; border-radius:8px; padding:12px 16px; font-size:13px; line-height:1.8; margin-bottom:28px; }
.note b { color:#8A5A00; }
section.res { background:#FFF; border:1px solid #E3E7EE; border-radius:10px; padding:18px 20px 22px; margin-bottom:26px; }
section.res > h2 { font-size:16px; margin:0 0 2px; }
section.res > p.meta { color:#5B6472; font-size:12px; margin:0 0 14px; }
.badge-warn { display:inline-block; background:#FEE4E2; color:#B42318; border-radius:10px; padding:1px 8px; font-size:11px; font-weight:600; margin-left:8px; }
.page-block { margin-bottom:18px; }
.page-block > h3 { font-size:13px; color:#33415C; margin:0 0 8px; font-weight:600; }
.pair { display:grid; grid-template-columns:1fr 1fr; gap:14px; }
figure { margin:0; background:#FBFCFE; border:1px solid #E3E7EE; border-radius:8px; overflow:hidden; }
figcaption { font-size:12px; color:#5B6472; padding:6px 10px; border-bottom:1px solid #EDF0F5; background:#F7F9FC; }
img { display:block; width:100%; height:auto; }
@media (max-width:1100px){ .pair { grid-template-columns:1fr; } }
.page-block summary { cursor:pointer; font-size:12px; color:#5B6472; padding:6px 0; } .page-block summary:hover { color:#1A2233; }
</style></head><body>
<h1>UI 风格与多分辨率预览对比</h1>
<div class="sub">离屏渲染 · 方案D（已落地定版）vs 方案B（留档）· 4 档分辨率</div>
<div class="note">
<b>方案D 已落地定版（2026-11-02，最终版）。</b>app.py 全局样式替换为紫罗兰数据看板风（主色 #7C5CFC、
底色 #F4F5FB、卡片 14px 圆角 + 淡紫投影 blur24/dy5/alpha42），产品投影参数同步调整；
58 项自动化测试全部通过（含方案D 令牌与投影参数校验）。<br>
主区为「方案B（留档）vs 方案D（落地）」；改造前/方案C/方案A 收进折叠区。<br>
适配：1366×768 完整可见（合计/立即保存/状态栏不被截断）；1080p@100%/125%、2K@150% 无截断。
</div>
"""]

    for cfg, label, desc in CONFIGS:
        info_a = manifests.get(("planA", cfg))
        clamp_note = ""
        if info_a and info_a.get("clamped"):
            clamp_note = ('<span class="badge-warn">触发最小尺寸 1160×760，'
                          f'实际渲染 {info_a["actual"][0]}×{info_a["actual"][1]}</span>')
        parts.append(f'<section class="res"><h2>{label}{clamp_note}</h2>'
                     f'<p class="meta">{desc}</p>')
        # 整窗对比
        parts.append('<div class="page-block"><h3>整窗（含标题区 / 页签 / 状态栏）</h3>'
                     '<div class="pair">')
        for style_key, style_label in STYLES:
            parts.append(img(f"{style_key}/{cfg}/window.png", style_label))
        parts.append('</div></div>')
        # 分页对比
        for key, page_label in PAGES:
            parts.append(f'<div class="page-block"><h3>{page_label}</h3><div class="pair">')
            for style_key, style_label in STYLES:
                parts.append(img(f"{style_key}/{cfg}/{key}.png",
                                 f"{style_label} · {page_label}"))
            parts.append('</div></div>')
        # 与现状样式对比（折叠）
        parts.append('<details class="page-block"><summary>方案C 与「现状样式」对比（点开）</summary>')
        for key, page_label in PAGES:
            parts.append(f'<div class="page-block"><h3>{page_label}</h3><div class="pair">')
            for style_key, style_label in [("current", "现状样式"), ("planC", "方案C · 玻璃拟态")]:
                parts.append(img(f"{style_key}/{cfg}/{key}.png",
                                 f"{style_label} · {page_label}"))
            parts.append('</div></div>')
        parts.append('</details>')
        # 方案A 留档（已否决）
        parts.append('<details class="page-block"><summary>方案A · Linear 冷静极简（已否决，点开留档对比）</summary>')
        for key, page_label in PAGES:
            parts.append(f'<div class="page-block"><h3>{page_label}</h3><div class="pair">')
            for style_key, style_label in [("current", "现状样式"), ("planA", "方案A（已否决）")]:
                parts.append(img(f"{style_key}/{cfg}/{key}.png",
                                 f"{style_label} · {page_label}"))
            parts.append('</div></div>')
        parts.append('</details>')
        parts.append('</section>')

    parts.append("</body></html>")
    out = PREVIEW / "预览对比.html"
    out.write_text("\n".join(parts), encoding="utf-8")
    print("已生成:", out)


if __name__ == "__main__":
    main()
