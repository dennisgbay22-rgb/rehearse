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
        page.screenshot(path=os.path.join(OUT, "social.jpg"), type="jpeg", quality=90)  # small enough for WhatsApp to show
        for name in ("logo-light", "logo-dark"):
            page = browser.new_page(device_scale_factor=2)
            page.goto("file://" + os.path.join(SRC, name + ".html"))
            page.wait_for_timeout(300)
            page.locator("#logo").screenshot(path=os.path.join(OUT, name + ".png"), omit_background=True)
        # The mark goes into the page itself: a page made with set_content may not load files from disk, and an
        # <img> pointing at one comes out as a broken-image picture. The phone icon gets the site's light paper
        # behind it (iPhones fill a transparent icon with black); the tab icon stays transparent.
        with open(os.path.join(SRC, "mark-on-light.svg"), encoding="utf-8") as f:
            mark = f.read()
        for size, name, paper, inset in ((180, "apple-touch-icon.png", "#EEF1EF", 0.16),
                                         (512, "icon-512.png", "#EEF1EF", 0.16),
                                         (32, "favicon-32.png", "transparent", 0.0)):
            page = browser.new_page(viewport={"width": size, "height": size}, device_scale_factor=1)
            pad = round(size * inset)
            page.set_content('<html style="margin:0;background:%s"><body style="margin:0">'
                             '<div style="box-sizing:border-box;width:%dpx;height:%dpx;padding:%dpx">%s</div>'
                             '<style>svg{width:100%%;height:100%%;display:block}</style></body></html>'
                             % (paper, size, size, pad, mark))
            page.wait_for_timeout(200)
            page.screenshot(path=os.path.join(OUT, name), omit_background=paper == "transparent")
        browser.close()
    for name in ("mark.svg", "mark-on-light.svg"):
        shutil.copyfile(os.path.join(SRC, name), os.path.join(OUT, name))
    print("wrote", ", ".join(sorted(os.listdir(OUT))))


if __name__ == "__main__":
    main()
