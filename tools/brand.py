"""Render Rehearse's brand assets (logo, social preview, favicons) from tools/brand/*.html with a headless browser.

    python tools/brand.py
"""
import os
import shutil

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "brand")
OUT = os.path.join(os.path.dirname(HERE), "docs", "assets")


def main():
    os.makedirs(OUT, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 640}, device_scale_factor=1)
        page.goto("file://" + os.path.join(SRC, "social.html"))
        page.wait_for_timeout(400)
        page.screenshot(path=os.path.join(OUT, "social.png"))
        for name in ("logo-light", "logo-dark"):
            page = browser.new_page(device_scale_factor=2)
            page.goto("file://" + os.path.join(SRC, name + ".html"))
            page.wait_for_timeout(300)
            page.locator("#logo").screenshot(path=os.path.join(OUT, name + ".png"), omit_background=True)
        for size, name in ((180, "apple-touch-icon.png"), (32, "favicon-32.png")):
            page = browser.new_page(viewport={"width": size, "height": size}, device_scale_factor=1)
            page.set_content('<html style="margin:0;background:transparent"><body style="margin:0">'
                             '<img src="file://%s" style="width:%dpx;height:%dpx;display:block"></body></html>'
                             % (os.path.join(SRC, "mark-on-light.svg"), size, size))
            page.wait_for_timeout(200)
            page.screenshot(path=os.path.join(OUT, name), omit_background=True)
        browser.close()
    for name in ("mark.svg", "mark-on-light.svg"):
        shutil.copyfile(os.path.join(SRC, name), os.path.join(OUT, name))
    print("wrote", ", ".join(sorted(os.listdir(OUT))))


if __name__ == "__main__":
    main()
