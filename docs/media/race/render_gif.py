#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""race.gif from race.svg: the animation is stopped at each frame's time in a headless Chromium and photographed.

    render_gif.py                       write race.gif
    render_gif.py --stills DIR T ...    write PNG files of both themes, and one with reduced motion, at T seconds after the start

Needs Playwright with Chromium, and Pillow. The GIF carries the sha256 of the SVG as a comment; make_race.py --check reads it."""
import hashlib
import io
import sys
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

import make_race as mr

FPS = 20
SEEK = "t => document.getAnimations().forEach(a => { a.pause(); a.currentTime = t * 1000 })"


def main():
    src = (mr.HERE / "race.svg").read_bytes()
    d = mr.load()
    total = round(mr.PRE + d["tk"] + mr.HOLD, 2)
    with sync_playwright() as p:
        b = p.chromium.launch()

        def page(theme, motion="no-preference"):
            pg = b.new_page(viewport={"width": mr.W, "height": mr.H}, color_scheme=theme, reduced_motion=motion)
            pg.set_content(f"<style>body{{margin:0;background:{'#fff' if theme == 'light' else '#0d1117'}}}svg{{display:block}}</style>{src.decode()}")
            return pg

        def shot(pg, t):
            pg.evaluate(SEEK, t)
            return Image.open(io.BytesIO(pg.screenshot())).convert("RGB")

        if sys.argv[1:2] == ["--stills"]:
            out = Path(sys.argv[2])
            for theme in ("light", "dark"):
                pg = page(theme)
                for t in map(float, sys.argv[3:]):
                    shot(pg, mr.PRE + t).save(out / f"{theme}_{t:05.2f}.png")
                shot(page(theme, "reduce"), 0).save(out / f"{theme}_reduced.png")
            return
        pg = page("light")
        # one frame every 1/FPS s while something moves, then one long frame
        times = [i / FPS for i in range(int((mr.PRE + d["tk"]) * FPS) + 1)] + [mr.PRE + d["tk"] + 0.02]
        times = [0.0] + [t for t in times if t > mr.PRE]
        shots = [shot(pg, t) for t in times]
        b.close()
    # one palette for all frames, from a sheet of the busiest ones
    pick = [shots[i] for i in (0, 4, len(shots) // 2, -1)]
    sheet = Image.new("RGB", (mr.W, mr.H * len(pick)))
    for i, s in enumerate(pick):
        sheet.paste(s, (0, i * mr.H))
    top = []                    # exact colours, so that flat areas stay true; well apart, because Pillow's look-up is coarse
    for _, c in sorted(sheet.getcolors(1 << 24), reverse=True):
        if len(top) < 64 and all(max(abs(a - b) for a, b in zip(c, o)) >= 10 for o in top):
            top.append(c)
    pal = Image.new("P", (1, 1))
    pal.putpalette([v for c in top for v in c])
    frames = [s.quantize(palette=pal, dither=Image.Dither.NONE) for s in shots]
    ends = [round(t * 100) for t in times[1:]] + [round(total * 100)]
    starts = [round(t * 100) for t in times]
    frames[0].save(mr.HERE / "race.gif", save_all=True, append_images=frames[1:], loop=0, optimize=False, disposal=1,
                   duration=[(e - s) * 10 for s, e in zip(starts, ends)],
                   comment=b"race.svg sha256 " + hashlib.sha256(src).hexdigest().encode())
    print("wrote race.gif,", (mr.HERE / "race.gif").stat().st_size, "bytes,", len(frames), "frames")


if __name__ == "__main__":
    main()
