"""Film the live demo for the README: a real AI does a task on the public page, and Rehearse holds its changes.

    python tools/film_live.py [TASK]      writes docs/assets/live.gif, and the pictures one by one to a folder it names

Nothing on the screen is made up or put right afterwards. Only the waits are shorter: each picture stays long enough to read.
"""
import asyncio
import io
import os
import re
import sys
import tempfile

from PIL import Image, ImageDraw
from playwright.async_api import async_playwright, expect

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = "https://dennisgbay22-rgb.github.io/rehearse/demo.html"
MADE_UP = "defect|damag|broken|fault|malfunction|not work|issue|problem|quality"  # none of it is in the task or in the shop
W, H, SCALE = 760, 640, 1.5
frames = []


async def main():
    async with async_playwright() as p:
        proxy = os.environ.get("HTTPS_PROXY")
        b = await p.chromium.launch(proxy={"server": proxy} if proxy else None)
        pg = await b.new_page(viewport={"width": W, "height": H}, device_scale_factor=SCALE)
        await pg.goto(PAGE, timeout=90000)
        await expect(pg.locator("#check")).to_contain_text("Nothing has changed", timeout=120000)

        async def shot(ms, at=None, above=16, press=None):
            """One picture. at: what stands near its top. press: what is about to be clicked, shown with a ring."""
            if at:
                await pg.evaluate("([at, above]) => { document.querySelector(at).scrollIntoView(); scrollBy(0, -above); }", [at, above])
            await pg.wait_for_timeout(200)
            im = Image.open(io.BytesIO(await pg.screenshot())).convert("RGB")
            if press:
                q = await pg.locator(press).first.bounding_box()
                x, y = (q["x"] + q["width"] / 2) * SCALE, (q["y"] + q["height"] / 2) * SCALE
                ImageDraw.Draw(im).ellipse([x - 27, y - 27, x + 27, y + 27], outline=(214, 90, 30), width=6)
            if frames and frames[-1][0].tobytes() == im.tobytes():
                frames[-1][1] += ms
            else:
                frames.append([im, ms])

        if len(sys.argv) > 1:
            await pg.fill("#live-task", sys.argv[1])
        send = "#live button[type=submit]"
        await shot(2200, "#live")
        await shot(900, press=send)
        await pg.click(send)
        log, seen = pg.locator("#live-log"), 0
        while not await pg.locator("#live-log .end").count():
            n = await log.locator("li .got").count()
            if n > seen:
                seen = n
                await shot(1700, "#live")
            await pg.wait_for_timeout(100)
        await shot(3000, "#live")
        print(await log.inner_text())
        await shot(900, press="#live-look")
        await pg.click("#live-look")
        await pg.wait_for_timeout(1200)
        await shot(3000, "#headline")
        async def ids(kind):
            return await pg.evaluate("(k) => [...document.querySelectorAll('#list [data-id]')].filter((e) => e.innerText.includes(k)).map((e) => e.dataset.id)", kind)

        refund, email = (await ids("/refunds"))[0], (await ids("Email to"))[0]
        await pg.click("#list [data-more=%s]" % email)
        said = await pg.locator("#list [data-id=%s]" % email).inner_text()
        await shot(4600, "#list [data-id=%s]" % email, 120)
        if not re.search(MADE_UP, said, re.I):
            sys.exit("This time the AI made nothing up. Read the email, and film it in the way that a person would decide:\n" + said)
        tick = "[data-tick=%s]" % email  # nobody told the AI why: the reason in the email is its own, so the email stays out
        await shot(1100, press=tick)
        await pg.click(tick)
        await shot(2200)
        await pg.wait_for_timeout(1300)
        await shot(1000, press="#apply")
        await pg.click("#apply")
        await expect(pg.locator("#note")).to_contain_text("Applied 1 change", timeout=30000)
        await pg.click("#list [data-more=%s]" % email)
        await expect(pg.locator("#check")).to_contain_text("Nothing has changed", timeout=30000)
        if not await pg.locator("#done [data-id=%s]" % refund).is_visible():
            await pg.click("#donesum")
        if not await pg.locator("#done [data-id=%s] .detail" % refund).is_visible():
            await pg.click("#done [data-more=%s]" % refund)
        await shot(5000, "#headline")
        await b.close()

asyncio.run(main())
folder = tempfile.mkdtemp(prefix="film")
for i, (f, _) in enumerate(frames):
    f.save(os.path.join(folder, "%02d.png" % i))
pal = [f.quantize(colors=96, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE) for f, _ in frames]
out = os.path.join(ROOT, "docs", "assets", "live.gif")
pal[0].save(out, save_all=True, append_images=pal[1:], duration=[ms for _, ms in frames], loop=0, optimize=False)
print("wrote", out, os.path.getsize(out) // 1024, "KB,", len(frames), "pictures in", folder)
