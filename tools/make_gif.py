"""Record docs/assets/demo.gif from the in-browser demo (the real review page on recorded data)."""
import asyncio
import io
import os
import sys

from PIL import Image
from playwright.async_api import async_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W, H = 1100, 720
frames = []


async def shot(pg, ms):
    frames.append((Image.open(io.BytesIO(await pg.screenshot())).convert("RGB"), ms))


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path=os.environ.get("CHROME", "/usr/bin/google-chrome"),
                                    args=["--no-proxy-server"])
        pg = await b.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        await pg.goto("file://" + os.path.join(ROOT, "docs", "demo.html"))
        await pg.wait_for_timeout(1400)
        await pg.evaluate("window.scrollTo(0, 0)")
        await shot(pg, 2200)
        await pg.click("[data-more=u5]")
        await pg.wait_for_timeout(250)
        await pg.evaluate("document.querySelector('[data-id=u5]').scrollIntoView({block: 'start'}); window.scrollBy(0, -90)")
        await shot(pg, 2600)
        await pg.evaluate("window.scrollTo(0, 0)")
        await pg.click("[data-tick=u1]")
        await pg.wait_for_timeout(300)
        await shot(pg, 2600)
        await pg.click("[data-tick=u5]")
        await pg.wait_for_timeout(300)
        await shot(pg, 2000)
        for u in ("u3", "u4", "u6"):
            await pg.click("[data-tick=%s]" % u)
            await pg.wait_for_timeout(120)
        await pg.click("#demo-world")
        await pg.wait_for_timeout(1300)
        await pg.evaluate("document.querySelector('[data-id=u3]').scrollIntoView({block: 'start'}); window.scrollBy(0, -140)")
        await shot(pg, 2800)
        await pg.evaluate("window.scrollTo(0, 0)")
        await pg.click("#demo-world")
        await pg.wait_for_timeout(1300)
        await shot(pg, 1000)
        await pg.wait_for_function("!document.getElementById('apply').disabled")
        await pg.click("#apply")
        await pg.wait_for_timeout(250)
        await shot(pg, 700)
        await pg.wait_for_function("document.querySelectorAll('#done [data-id]').length >= 6", timeout=10000)
        await pg.wait_for_timeout(300)
        await pg.click("#donesum")
        await pg.wait_for_timeout(300)
        await pg.evaluate("document.querySelector('#done [data-id=u5]').scrollIntoView({block: 'start'}); window.scrollBy(0, -120)")
        await shot(pg, 3600)
        await b.close()


asyncio.run(main())
pal = [f.quantize(colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE) for f, _ in frames]
out = os.path.join(ROOT, "docs", "assets", "demo.gif")
pal[0].save(out, save_all=True, append_images=pal[1:], duration=[ms for _, ms in frames], loop=0, optimize=False)
print("wrote", out, os.path.getsize(out) // 1024, "KB,", len(frames), "frames")
