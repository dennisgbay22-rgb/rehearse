"""Record docs/assets/demo.gif from the live demo: the real Rehearse, on what a real AI agent asked for. Without the repair, the tests say no.

    python tools/make_gif.py [FOLDER]     FOLDER has Pyodide's files, for a computer without a way to its server
"""
import asyncio
import functools
import http.server
import io
import os
import sys
import threading

from PIL import Image
from playwright.async_api import async_playwright, expect

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W, H = 1100, 720
TYPES = {"wasm": "application/wasm", "mjs": "text/javascript", "json": "application/json"}
frames = []


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


async def local(route):
    name = route.request.url.rsplit("/", 1)[1]
    await route.fulfill(path=os.path.join(sys.argv[1], name), headers={
        "Access-Control-Allow-Origin": "*", "Content-Type": TYPES.get(name.rsplit(".", 1)[1], "application/octet-stream")})


async def main(address):
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        if len(sys.argv) > 1:
            await pg.route("https://cdn.jsdelivr.net/**", local)
        await pg.goto(address)
        apply, said = pg.locator("#apply"), pg.locator("#note")

        async def shot(ms, at=None, above=110):
            """One picture. at: what stands near its top."""
            await pg.wait_for_timeout(300)
            await pg.evaluate("([at, above]) => { scrollTo(0, 0); if (at) { document.querySelector(at).scrollIntoView(); scrollBy(0, -above); } }", [at, above])
            await pg.wait_for_timeout(150)
            frames.append((Image.open(io.BytesIO(await pg.screenshot())).convert("RGB"), ms))

        await expect(pg.locator("#check")).to_contain_text("Nothing has changed", timeout=90000)
        await pg.add_style_tag(content=".demo-bar,#find,#asks,#wiwrap{display:none!important}")
        await expect(apply).to_have_text("Apply 7 changes")
        await shot(2600)
        await pg.click("#list [data-more=u1]")  # the repair
        await shot(3400, "#list [data-id=u1]")
        await pg.click("#list [data-more=u1]")
        await pg.click("[data-tick=u1]")  # everything but the repair, and the tests have to pass first
        await pg.click("[data-must]")
        await expect(apply).to_have_text("Test, then apply 6 changes")
        await shot(3400, "#runs", 330)
        await pg.click("#apply")
        await expect(said).to_contain_text("Nothing was applied", timeout=60000)
        await shot(5200, "#runs", 60)
        await pg.click("[data-run]")
        await pg.click("[data-tick=u1]")
        await expect(apply).to_have_text("Test, then apply 7 changes")
        await pg.click("#apply")
        await expect(said).to_contain_text("Applied 7 changes.", timeout=60000)
        if not await pg.locator("#done [data-id=u4]").is_visible():
            await pg.click("#donesum")
        await shot(5000)
        await b.close()

server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=os.path.join(ROOT, "docs")))
threading.Thread(target=server.serve_forever, daemon=True).start()
asyncio.run(main("http://127.0.0.1:%d/demo.html" % server.server_address[1]))
pal = [f.quantize(colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE) for f, _ in frames]
out = os.path.join(ROOT, "docs", "assets", "demo.gif")
pal[0].save(out, save_all=True, append_images=pal[1:], duration=[ms for _, ms in frames], loop=0, optimize=False)
print("wrote", out, os.path.getsize(out) // 1024, "KB,", len(frames), "frames")
