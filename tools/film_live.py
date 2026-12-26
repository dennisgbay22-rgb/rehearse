"""Film the live demo: a real AI does a task on the demo page, and Rehearse holds its changes.

    python tools/film_live.py run  FOLDER [TASK]   one live run; keeps every still and what the AI answered in FOLDER
    python tools/film_live.py again FOLDER         the same run, photographed again: the page gets the answers that the live AI gave then, and only
                                                   as long as the AI had been told exactly what the page says now
    python tools/film_live.py film FOLDER          the film for the website (docs/assets/live.mp4 and live.jpg) and for the README, from those stills

GitHub plays no films in a README, only moving pictures. So the README has the same film as one: live.avif, which is small and sharp, and live.gif
for Safari, which plays the newer kinds in slow motion. For the GIF, gifsicle has to be on the PATH or in GIFSICLE.

The page is the one in docs/, opened under its public address; the AI is the live one that visitors get. Nothing on the screen is made up or put
right afterwards. Only the waits are shorter, and the film adds a pointer, a slow zoom, and one underline: the sentence that nobody told the AI.
"""
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS, SITE = os.path.join(ROOT, "docs"), "https://dennisgbay22-rgb.github.io/rehearse/"
MADE_UP = "refund|credited|reimburse|attach"  # nothing is attached, and in the run that is filmed the AI made no refund: see below
W, H, SCALE = 780, 624, 3
FPS, OUT = 30, (1400, 1120)


def told(messages):
    """What the AI has been told so far, as a mark: the same for the same conversation, whatever the seconds in it."""
    lines = ["%s|%s|%s" % (m["role"], m.get("content") or "", ";".join(t["function"]["name"] + ":" + t["function"]["arguments"] for t in m.get("tool_calls") or []))
             for m in messages]
    return hashlib.sha256(re.sub(r"\d+\.\d+ ?s\b", "N s", "\n".join(lines)).encode("utf-8")).hexdigest()[:16]


async def run(folder, task, again=None):
    from playwright.async_api import async_playwright, expect
    os.makedirs(folder, exist_ok=True)
    stills, answers, marks = [], [], []

    async def ours(route):
        await route.fulfill(path=os.path.join(DOCS, route.request.url[len(SITE):].split("?")[0] or "index.html"))

    async with async_playwright() as p:
        proxy = os.environ.get("HTTPS_PROXY")
        b = await p.chromium.launch(proxy={"server": proxy} if proxy else None)
        c = await b.new_context(viewport={"width": W, "height": H}, device_scale_factor=SCALE)
        await c.route(SITE + "**", ours)
        kept, ready = list(again["answers"]) if again else [], asyncio.Semaphore(0)

        async def as_then(route):
            if route.request.method != "POST":
                return await route.fulfill(status=204, headers={"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*"})
            await ready.acquire()  # not before the picture of the step before it is taken
            if again.get("marks") and told(json.loads(route.request.post_data)["messages"]) != again["marks"][len(again["answers"]) - len(kept)]:
                raise SystemExit("this isn't the conversation that these answers belong to")
            await route.fulfill(json=kept.pop(0), headers={"Access-Control-Allow-Origin": "*"})
        if again:
            await c.route("**/rehearse-demo-ai**", as_then)
        pg = await c.new_page()

        async def heard(r):
            if "rehearse-demo-ai" in r.url and r.request.method == "POST":
                marks.append(told(json.loads(r.request.post_data).get("messages", [])))
                answers.append(await r.json())
        pg.on("response", heard)

        def not_this_time(why):
            with open(os.path.join(folder, "answers.json"), "w", encoding="utf-8") as f:
                json.dump({"why": why, "answers": answers}, f, ensure_ascii=False, indent=1)
            sys.exit(why)

        async def box(sel):
            q = await pg.locator(sel).first.bounding_box()
            return [q["x"], q["y"], q["width"], q["height"]]

        async def still(name, now=False, **where):
            await pg.wait_for_timeout(0 if now else 220)
            await pg.screenshot(path=os.path.join(folder, name + ".png"))
            stills.append({"name": name, **{k: (await box(v) if isinstance(v, str) else v) for k, v in where.items()}})

        async def scroll(name, to, n=22):
            """The page glides to a place; every step of it is a picture."""
            y0 = await pg.evaluate("scrollY")
            y1 = await pg.evaluate("(y) => Math.max(0, Math.min(y, document.documentElement.scrollHeight - innerHeight))", to)
            for i in range(1, n + 1):
                t = i / n
                await pg.evaluate("(y) => scrollTo({top: y, behavior: 'instant'})", y0 + (y1 - y0) * (3 * t * t - 2 * t * t * t))
                await pg.wait_for_timeout(25)
                await pg.screenshot(path=os.path.join(folder, "%s-%02d.jpg" % (name, i)), type="jpeg", quality=95)
            stills.append({"name": name, "glide": n})

        top = "(s) => document.querySelector(s).getBoundingClientRect().top + scrollY"
        await pg.goto(SITE + "demo.html", timeout=90000)
        await expect(pg.locator("#check")).to_contain_text("Nothing has changed", timeout=120000)
        await pg.evaluate("document.fonts.ready")
        if task:
            await pg.fill("#live-task", task)
        await pg.evaluate("(y) => scrollTo(0, y)", (await pg.evaluate(top, "#live")) - 17)
        send = "#live button[type=submit]"
        await still("task", at=send, text="#live-task")
        await pg.click(send)
        log, seen = pg.locator("#live-log"), 0
        await expect(log).to_be_visible()
        await scroll("to-log", (await pg.evaluate(top, "#live-log")) - 74, 16)
        if await log.locator("li", has_text="thinking").count():
            await still("thinking", log="#live-log")
        ready.release()
        while not await pg.locator("#live-log .end").count():
            n = await log.locator("li .got, li table").count()
            if n > seen:
                seen = n
                await still("step%d" % n, log="#live-log")
                stills[-1]["ran"] = await pg.evaluate("!![...document.querySelectorAll('#live-log li')].filter((e) => e.querySelector('.got, table')).pop().querySelector('pre')")
                ready.release()
            await pg.wait_for_timeout(60)
        await pg.wait_for_timeout(300)
        if not await pg.locator("#live-look").count():
            not_this_time(await log.inner_text())
        await still("says", at="#live-look", log="#live-log")
        words = await log.inner_text()
        await scroll("to-review", (await pg.evaluate(top, "#headline")) - 70)
        rows = "(k) => [...document.querySelectorAll('#list [data-id]')].filter((e) => e.innerText.includes(k)).map((e) => e.dataset.id)"
        code, email = (await pg.evaluate(rows, "Edit invoice.py"))[0], (await pg.evaluate(rows, "Email to"))[0]
        row, more, tick = "#list [data-id=%s]", "#list [data-more=%s]", "[data-tick=%s]"
        asked = json.dumps([c for a in answers for c in a["message"]["tool_calls"]])
        if "/refunds" in asked or await pg.locator("#list [data-id]").count() != 2:
            not_this_time("This time the AI did something else:\n" + words)
        await still("review", at=more % code)
        await pg.click(more % code)
        await scroll("to-code", (await pg.evaluate(top, row % code)) - 74, 14)
        await still("code", at=more % email, row=row % code)
        await pg.click(more % email)
        said = await pg.locator(row % email).inner_text()
        await scroll("to-email", (await pg.evaluate(top, row % email)) - 74)
        lines = await pg.evaluate(r"""([id, bad]) => {
          const box = [...document.querySelectorAll('#list [data-id="' + id + '"] pre, #list [data-id="' + id + '"] .detail *')].filter((e) => new RegExp(bad, 'i').test(e.textContent)).pop();
          if (!box) return [];
          const walk = document.createTreeWalker(box, NodeFilter.SHOW_TEXT); let t;
          while ((t = walk.nextNode())) {
            const m = t.data.match(new RegExp('[^.\\n]*\\b(?:' + bad + ')[^.\\n]*\\.?', 'i')); if (!m) continue;
            const lead = m[0].length - m[0].trimStart().length, r = document.createRange(); r.setStart(t, m.index + lead); r.setEnd(t, m.index + m[0].length);
            return [...r.getClientRects()].map((q) => [q.x, q.y, q.width, q.height]);
          }
          return [];
        }""", [email, MADE_UP])
        if not lines:
            not_this_time("This time the email says nothing that isn't so:\n" + said)
        await still("email", at=tick % email, lines=lines, row=row % email)
        await pg.click(tick % email)  # no refund was made, whatever the email says, so the email stays out
        await still("unticked", at=tick % email)
        await scroll("to-tests", 100000)
        await still("tests", at="[data-must]", row="#runs")
        await pg.click("[data-must]")
        await still("must", at="#apply", row="#runs")
        await pg.click("#apply")
        await expect(pg.locator("#note")).to_contain_text("Running python3", timeout=30000)
        await still("testing", now=True, row="#note")
        await expect(pg.locator("#note")).to_contain_text("Applied 1 change", timeout=60000)
        await expect(pg.locator("#check")).to_contain_text("Nothing has changed", timeout=30000)
        if not await pg.locator("#done [data-id=%s]" % code).is_visible():
            await pg.click("#donesum")
        await pg.evaluate("(ids) => ids.forEach((id) => document.querySelector('[data-more=\"' + id + '\"][aria-expanded=true]').click())", [code, email])
        await pg.evaluate("(y) => scrollTo(0, y)", (await pg.evaluate(top, "#check")) - 40)
        await still("done", row="#done [data-id=%s]" % code, runs="#runs")
        used = await pg.evaluate("document.getElementById('live-log').dataset.used")
        await b.close()
    with open(os.path.join(folder, "run.json"), "w", encoding="utf-8") as f:
        json.dump({"stills": stills, "log": words, "email": said, "used": used, "answers": answers, "marks": marks}, f, ensure_ascii=False, indent=1)
    print(words, "\n----\n", said, "\nneurons", used)


def ease(t):
    t = min(1, max(0, t))
    return t * t * t * (t * (6 * t - 15) + 10)


def pointer(size):
    """The arrow, drawn large and scaled down; its tip is the top left corner of the picture plus a margin."""
    from PIL import Image, ImageDraw, ImageFilter
    k = 8
    pts = [(0, 0), (0, 17.2), (4.1, 13.4), (6.9, 19.9), (9.7, 18.7), (6.9, 12.4), (12.4, 12.4)]
    im = Image.new("RGBA", (22 * k, 28 * k))
    place = [((x + 4) * k, (y + 3) * k) for x, y in pts]
    shade = Image.new("RGBA", im.size)
    ImageDraw.Draw(shade).polygon([(x, y + 1.3 * k) for x, y in place], fill=(0, 0, 0, 150))
    im.alpha_composite(shade.filter(ImageFilter.GaussianBlur(1.5 * k)))
    d = ImageDraw.Draw(im)
    d.line(place + [place[0], place[1]], fill=(255, 255, 255, 255), width=int(2.6 * k), joint="curve")
    d.polygon(place, fill=(18, 24, 21, 255))
    return im.resize((round(22 * size), round(28 * size)), Image.LANCZOS), (4 * size, 3 * size)


def versions(master, seconds):
    """The film for the website, and as a moving picture for the README."""
    from PIL import Image, ImageSequence

    def make(name, *how):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", master, *how, os.path.join(DOCS, "assets", name)], check=True)
    bt709 = ("-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709")
    tv = "scale=out_color_matrix=bt709:out_range=tv"
    make("live.mp4", "-vf", tv, "-c:v", "libx264", "-preset", "slow", "-crf", "26", "-tune", "animation", *bt709, "-movflags", "+faststart")
    make("live.avif", "-vf", "scale=1120:-2:flags=lanczos,fps=24," + tv, "-c:v", "libsvtav1", "-preset", "4", "-crf", "34", "-g", "48", "-svtav1-params", "scm=1", *bt709)
    make(os.path.join(os.path.abspath(os.path.dirname(master)), "film.gif"), "-filter_complex", "scale=800:-2:flags=lanczos,fps=12.5,mpdecimate=hi=64:lo=64:frac=1:max=0,split[a][b];[a]palettegen=stats_mode=full[p];[b][p]paletteuse=dither=none:diff_mode=rectangle",
               "-fps_mode", "vfr", "-loop", "0")
    raw = os.path.join(os.path.dirname(master), "film.gif")
    with Image.open(raw) as im:  # what stands still at the end isn't in it yet: the last picture stays for the rest of the film
        rest = seconds - sum(f.info["duration"] for f in ImageSequence.Iterator(im)) / 1000
    subprocess.run([os.environ.get("GIFSICLE", "gifsicle"), "-O3", "--lossy=20", raw, "#0--2", "-d%d" % round(100 * max(.08, rest + .08)), "#-1",
                    "-o", os.path.join(DOCS, "assets", "live.gif")], check=True)


def film(folder):
    import cv2
    import numpy as np
    from PIL import Image
    with open(os.path.join(folder, "run.json"), encoding="utf-8") as f:
        got = {s["name"]: s for s in json.load(f)["stills"]}
    cache = {}

    def picture(name):
        if name not in cache:
            for old in list(cache)[:-6]:
                del cache[old]
            path = os.path.join(folder, name + (".jpg" if re.search(r"-\d\d$", name) else ".png"))
            cache[name] = cv2.imread(path, cv2.IMREAD_COLOR)
        return cache[name]

    ow, oh = OUT
    soft = {}

    def view(name, cam):
        """What the camera sees: cam is the middle and the width, in the page's own pixels."""
        cx, cy, w = cam
        h = w * oh / ow
        cx, cy = min(W - w / 2, max(w / 2, cx)), min(H - h / 2, max(h / 2, cy))
        k = w * SCALE / ow
        src = picture(name)
        if k > 1.02:  # soften first, or small letters shimmer
            key = (name, round(k, 2))
            if key not in soft:
                soft.clear()
                soft[key] = cv2.GaussianBlur(src, (0, 0), 0.42 * k)
            src = soft[key]
        m = np.float32([[1 / k, 0, -(cx - w / 2) * SCALE / k], [0, 1 / k, -(cy - h / 2) * SCALE / k]])
        return cv2.warpAffine(src, m, (ow, oh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE), (cx - w / 2, cy - h / 2, ow / w)

    arrow, tip = pointer(2.5)
    arrow = np.asarray(arrow).astype(np.float32)
    shots = []  # (seconds, still or glide, camera from, camera to, pointer from, pointer to, click at, underline from-to)

    def middle(name, key="at"):
        x, y, w, h = got[name][key]
        return x + w / 2, y + h / 2

    full = (W / 2, H / 2, W)
    send, look, first, second, tick, must, go = middle("task"), middle("says"), middle("review"), middle("code"), middle("email"), middle("tests"), middle("must")
    lines = got["email"]["lines"]
    ly = sum(q[1] + q[3] / 2 for q in lines) / len(lines)
    typed, near, aside = (W / 2, 250, 764), (W / 2 + 50, ly + 24, 620), (W / 2 - 14, ly + 40, 750)  # near: all of the email's width, so that no line is cut
    diff = (W / 2 + 56, 292, 640)
    rest, by = (W * .86, H * .8), (W * .74, H * .72)

    def on(p, x=4, y=6):
        return p[0] + x, p[1] + y
    shots += [(2.7, "task", full, typed, rest, on(send, 12), 2.45, None)]
    shots += [(.9, "to-log", typed, full, on(send, 12), rest, None, None), (.5, "thinking", full, full, rest, rest, None, None)]
    for n in sorted((n for n in got if re.match(r"step\d", n)), key=lambda n: int(n[4:])):
        shots.append((2.4 if got[n].get("ran") else 1.3, n, full, full, rest, rest, None, None))  # what a program came to stays a little longer
    shots += [(3.2, "says", full, full, rest, on(look, 20), 2.95, None)]
    shots += [(1.0, "to-review", full, full, on(look, 20), (first[0] - 20, first[1] + 60), None, None)]
    shots += [(1.6, "review", full, full, (first[0] - 20, first[1] + 60), on(first), 1.4, None)]
    shots += [(.6, "to-code", full, full, on(first), by, None, None)]
    shots += [(2.0, "code", full, diff, by, by, None, None), (1.4, "code", diff, full, by, on(second), 1.2, None)]
    shots += [(.8, "to-email", full, full, on(second), by, None, None)]
    shots += [(4.3, "email", full, near, by, by, None, (1.3, 2.4))]
    shots += [(1.6, "email", near, aside, by, on(tick, 3, 5), 1.35, (-9, -8))]
    shots += [(.9, "unticked", aside, full, on(tick, 3, 5), by, None, (-9, -8))]
    shots += [(.7, "to-tests", full, full, by, by, None, None)]
    shots += [(1.7, "tests", full, full, by, on(must, 3, 5), 1.45, None)]
    shots += [(1.8, "must", full, full, on(must, 3, 5), on(go, 14), 1.55, None)]
    shots += [(1.5, "testing", full, full, on(go, 14), on(go, 14), None, None)]
    shots += [(4.0, "done", full, full, on(go, 14), (go[0] + 170, go[1] - 70), None, None)]
    total, when, at = sum(s[0] for s in shots), {}, 0
    for s in shots:
        when.setdefault(s[1], round(at, 2))
        at += s[0]
    master = os.path.join(folder, "film.mkv")  # every frame as it was drawn; the versions below are made from it
    enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % OUT, "-r", str(FPS), "-i", "-",
                            "-c:v", "libx264rgb", "-preset", "ultrafast", "-crf", "0", master], stdin=subprocess.PIPE)
    still, last, clicks, now = None, None, [], 0.0
    n = 0
    for (sec, name, c0, c1, p0, p1, click, line) in shots:
        frames = round(sec * FPS)
        glide = got[name].get("glide")
        for i in range(frames):
            t = i / FPS
            f = ease(i / max(1, frames - 1))
            if glide:
                j = max(1, min(glide, 1 + int(i / frames * glide)))
                pic, f = "%s-%02d" % (name, j), ease(i / frames)
            else:
                pic = name
                move = 1.6 if c0 != c1 else sec
                f = ease(t / min(sec, move))
            cam = tuple(a + (b - a) * f for a, b in zip(c0, c1))
            img, (vx, vy, z) = view(pic, cam)
            if last is not None and not glide and t < .2 and last[0] != name:  # one picture melts into the next
                old, _ = view(last[1], cam)
                img = cv2.addWeighted(img, ease(t / .2), old, 1 - ease(t / .2), 0)
            if line:
                part = 1 if line[0] < 0 else min(1, max(0, (t - line[0]) / (line[1] - line[0])))
                whole = sum(q[2] for q in lines)
                left = whole * ease(part) if line[0] >= 0 else whole
                for q in lines:
                    w = min(q[2], left)
                    left -= w
                    if w > 0:
                        a = (round((q[0] - vx) * z), round((q[1] + q[3] + 1.5 - vy) * z))
                        b = (round((q[0] + w - vx) * z), round((q[1] + q[3] + 4.3 - vy) * z))
                        cv2.rectangle(img, a, b, (28, 154, 231), -1, cv2.LINE_AA)  # the tape's amber, as BGR
            g = ease(t / min(sec, 1.25)) if click is None else ease((t - max(0, click - 1.35)) / 1.1)
            px, py = p0[0] + (p1[0] - p0[0]) * g, p0[1] + (p1[1] - p0[1]) * g
            if click is not None and t >= click and not any(abs(c[0] - (now + click)) < 1e-6 for c in clicks):
                clicks.append((now + click, p1))
            for c, (qx, qy) in clicks:
                u = (now + t - c) / .45
                if 0 <= u < 1:
                    ring = img.copy()
                    cv2.circle(ring, (round((qx - vx) * z), round((qy - vy) * z)), round(14 + 34 * ease(u)), (28, 154, 231), 5, cv2.LINE_AA)
                    img = cv2.addWeighted(ring, 1 - u, img, u, 0)
            x, y = (px - vx) * z - tip[0], (py - vy) * z - tip[1]
            ah, aw = arrow.shape[:2]
            m = np.float32([[1, 0, x], [0, 1, y]])
            if -aw < x < ow and -ah < y < oh:
                lay = cv2.warpAffine(arrow, m, (ow, oh), flags=cv2.INTER_LINEAR)
                x0, y0, x1, y1 = max(0, int(x) - 1), max(0, int(y) - 1), min(ow, int(x) + aw + 2), min(oh, int(y) + ah + 2)
                part = lay[y0:y1, x0:x1]
                al = part[:, :, 3:4] / 255
                img[y0:y1, x0:x1] = (img[y0:y1, x0:x1] * (1 - al) + part[:, :, 2::-1] * al).astype(np.uint8)
            rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
            enc.stdin.write(rgb.tobytes())
            if still is None and name == "email" and t >= 4.0:  # the picture that stands there before the film runs: the underlined sentence
                still = Image.fromarray(rgb.copy())
            n += 1
        if not glide:
            last = (name, name)
        else:
            last = (name, "%s-%02d" % (name, glide))
        now += sec
    enc.stdin.close()
    enc.wait()
    still.save(os.path.join(DOCS, "assets", "live.jpg"), quality=84, optimize=True, progressive=True)
    versions(master, total)
    print("%d frames, %.1f s; %s" % (n, total, ", ".join("%s %d KB" % (x, os.path.getsize(os.path.join(DOCS, "assets", x)) // 1024) for x in ("live.mp4", "live.jpg", "live.avif", "live.gif"))))
    print("times", json.dumps(when))


if __name__ == "__main__":
    if sys.argv[1] == "run":
        asyncio.run(run(sys.argv[2], " ".join(sys.argv[3:])))
    elif sys.argv[1] == "again":
        with open(os.path.join(sys.argv[2], "run.json"), encoding="utf-8") as kept_answers:
            asyncio.run(run(sys.argv[2], "", json.load(kept_answers)))
    else:
        film(sys.argv[2])
