# -*- coding: utf-8 -*-
"""把 方案B-藏蓝 / 方案D-暖砂 的设计稿各截成 6 张 1440×900（2x 输出）预览图。"""
from __future__ import annotations

import os
import pathlib
import sys

os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", r"E:\workbuddy-skills\ms-playwright")

from playwright.sync_api import sync_playwright  # noqa: E402

HERE = pathlib.Path(__file__).parent
NAMES = ["00-设计规范", "01-登录", "02-台账登记", "03-记录查询", "04-统计", "05-价格与项目设置"]
PLANS = ["方案B-藏蓝", "方案D-暖砂"]


def main() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1620, "height": 1040}, device_scale_factor=2)
        for plan in PLANS:
            html = HERE / plan / "设计稿.html"
            page.goto(html.as_uri())
            page.wait_for_load_state("load")
            page.evaluate("document.fonts.ready.then(()=>1)")
            page.wait_for_timeout(600)
            k = page.evaluate("document.querySelector('.canvas').getBoundingClientRect().width / 1440")
            print(f"{plan}: scale={k:.3f}")
            boxes = page.locator(".canvas")
            n = boxes.count()
            if n != len(NAMES):
                raise AssertionError(f"{plan} canvas 数量 {n} != {len(NAMES)}")
            out = HERE / plan / "预览图"
            out.mkdir(parents=True, exist_ok=True)
            for i, name in enumerate(NAMES):
                el = boxes.nth(i)
                el.scroll_into_view_if_needed()
                page.wait_for_timeout(120)
                el.screenshot(path=str(out / f"{name}.png"))
                print(f"  {name}.png")
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
