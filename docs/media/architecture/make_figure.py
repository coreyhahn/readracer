#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Writes the figure "a read's path through the chip": wide and narrow, light and dark.

    make_figure.py [OUT_DIR]    the four SVGs
    make_figure.py --png        read_path.png (1200 px wide) from read_path_light.svg; needs Chrome or Chromium
    make_figure.py --check      write nothing; exit 1 if an SVG is not what this script draws, or the PNG was not made from the light one

The figure's numbers are typed in here; README.md says where each is from. Standard library only."""
import hashlib
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

FONT = "system-ui,-apple-system,'Segoe UI',Helvetica,Arial,sans-serif"
# fpga = first categorical colour, limit = second, of the shared palette; host in neutral grey
THEMES = {
    "light": dict(bg="#ffffff", ink="#191919", ink2="#555555", fpga="#257de0", tint="#e6f1fe", region="#f5f9ff",
                  host="#efefef", hostln="#8a8a8a", limit="#f47230", limbg="#fff3ec", onfpga="#ffffff"),
    "dark": dict(bg="#191919", ink="#efefef", ink2="#b4b4b4", fpga="#338ced", tint="#17324f", region="#1b2530",
                 host="#333333", hostln="#8a8a8a", limit="#e76624", limbg="#3a2417", onfpga="#191919"),
}
ALT = ("A read's path through ReadRacer: reads go from the host over PCIe into the FPGA's input ring, through 16 lanes that cut and hash them, "
       "4 lookup engines that search a 16 GB table on four DDR4 channels, and 8 vote engines; the result returns to the host. "
       "The transfer to the card limits the speed today.")


class Fig:
    def __init__(self, w, h, t, x=0, y=0):
        self.t, self.o = t, [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x} {y} {w} {h}" width="{w}" height="{h}" role="img" '
            f'aria-labelledby="t d" font-family="{FONT}">',
            "<!-- SPDX-License-Identifier: Apache-2.0. Written by make_figure.py; do not edit. -->",
            f'<title id="t">A read\'s path through ReadRacer</title><desc id="d">{ALT}</desc>',
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{t["bg"]}"/>']

    def rect(self, x, y, w, h, fill, line=None, r=8, sw=1.5):
        s = f' stroke="{self.t[line]}" stroke-width="{sw}"' if line else ""
        self.o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{self.t[fill]}"{s}/>')

    def text(self, x, y, s, size=17, bold=False, col="ink", mid=False):
        self.o.append(f'<text x="{x}" y="{y}" font-size="{size}"' + (' font-weight="700"' if bold else "")
                      + (' text-anchor="middle"' if mid else "") + f' fill="{self.t[col]}">{s}</text>')

    def badge(self, x, y, n):
        self.o.append(f'<circle cx="{x}" cy="{y}" r="13" fill="{self.t["ink"]}"/>')
        self.text(x, y + 6, n, 16, True, "bg", True)

    def arrow(self, x1, y1, x2, y2, col="ink2", sw=2.5, head=8, both=False):
        """Straight horizontal or vertical arrow; the tip is at (x2, y2)."""
        dx, dy = (x2 > x1) - (x2 < x1), (y2 > y1) - (y2 < y1)
        c = self.t[col]

        def tip(x, y, ux, uy):
            bx, by = x - ux * head * 1.3, y - uy * head * 1.3
            self.o.append(f'<path d="M{x} {y}L{bx - uy * head * .8:.1f} {by - ux * head * .8:.1f}'
                          f'L{bx + uy * head * .8:.1f} {by + ux * head * .8:.1f}Z" fill="{c}"/>')
        a = head if both else 0
        self.o.append(f'<path d="M{x1 + dx * a} {y1 + dy * a}L{x2 - dx * head} {y2 - dy * head}" stroke="{c}" stroke-width="{sw}"/>')
        tip(x2, y2, dx, dy)
        if both:
            tip(x1, y1, -dx, -dy)

    def copies(self, x, y, cols, rows, s=14, gap=5):
        for r in range(rows):
            for c in range(cols):
                self.rect(x + c * (s + gap), y + r * (s + gap), s, s, "fpga", r=3)

    def __str__(self):
        return "\n".join(self.o + ["</svg>"]) + "\n"


def wide(t):
    f = Fig(1216, 442, t, -8, 24)
    # host, left and right
    for x, n, title, lines in ((8, "1", "DNA reads", ("FASTQ file,", "packed by", "32 threads")),
                               (1088, None, "Result", ("one line", "for each", "read pair"))):
        f.text(x + 52, 74, "Host", 19, True, mid=True)
        f.rect(x, 92, 104, 190, "host", "hostln")
        f.text(x + 52, 136, title, 17, True, mid=True)
        for i, s in enumerate(lines):
            f.text(x + 52, 166 + 23 * i, s, mid=True)
        if n:
            f.badge(x + 2, 92, n)
    # FPGA
    f.rect(196, 40, 808, 260, "region", "fpga", 12, 2)
    f.text(212, 70, "ReadRacer on the FPGA, 250 MHz", 19, True)
    for x, n, a, m in ((210, "2", "Input", "2 MiB"), (918, "6", "Output", "1 MiB")):
        f.rect(x, 92, 72, 190, "tint", "fpga")
        f.text(x + 36, 146, a, 17, True, mid=True)
        f.text(x + 36, 168, "ring", 17, True, mid=True)
        f.text(x + 36, 200, m, mid=True)
        f.badge(x + 2, 92, n)
    for x, w, n, title, lines, cnt in (
            (310, 170, "3", "Cut and hash", ("35-letter k-mers,", "31-letter minimizers"), "16 lanes"),
            (508, 212, "4", "Look up", ("up to 256 lookups", "in flight at once"), "4 lookup engines"),
            (748, 142, "5", "Vote", ("over the", "taxonomy tree"), "8 vote engines")):
        f.rect(x, 92, w, 190, "tint", "fpga")
        f.text(x + w / 2, 125, title, 19, True, mid=True)
        for i, s in enumerate(lines):
            f.text(x + w / 2, 152 + 22 * i, s, 16.5, mid=True)
        f.text(x + w / 2, 217, cnt, 17, True, mid=True)
        f.badge(x + 2, 92, n)
    f.copies(395 - 73.5, 232, 8, 2)
    f.copies(819 - 35.5, 232, 4, 2)
    for a, b in ((282, 310), (480, 508), (720, 748), (890, 918)):
        f.arrow(a + 2, 187, b - 2, 187)
    # table: one engine per channel
    f.rect(468, 334, 292, 122, "bg", "fpga")
    for i in range(4):
        cx = 614 + (i - 1.5) * 50
        f.rect(cx - 17, 232, 34, 33, "fpga", r=3)
        f.arrow(cx, 268, cx, 346, both=True, head=7, sw=2)
        f.rect(cx - 19, 348, 38, 32, "tint", "fpga", 4)
    f.text(614, 407, "Kraken 2's 16 GB table", 18, True, mid=True)
    f.text(614, 432, "split over 4 DDR4 channels", mid=True)
    # PCIe
    f.arrow(114, 187, 194, 187, "limit", 9, 14)
    f.text(154, 148, "PCIe", 18, True, mid=True)
    f.text(154, 168, "Gen3 x8", 16, mid=True)
    f.arrow(1006, 187, 1086, 187)
    f.text(1046, 148, "PCIe", 18, True, mid=True)
    # speed limit
    f.o.append(f'<path d="M154 200V334" stroke="{t["limit"]}" stroke-width="2" stroke-dasharray="5 4"/>')
    f.rect(8, 334, 420, 122, "limbg", "limit", 8, 2)
    f.text(26, 364, "Speed limit today: this transfer", 19, True)
    f.text(26, 392, "The reads do not arrive fast enough:")
    f.text(26, 415, "the FPGA waited for input 47 % of its time")
    f.text(26, 438, "(8 million read pairs, 16 GB index).", col="ink2")
    # key
    f.copies(800, 352, 1, 1, 16)
    f.text(826, 366, "One square is one copy of a unit.")
    f.text(826, 390, "All copies work at the same time.")
    return f


def narrow(t):
    f = Fig(390, 1046, t)

    def box(y, h, n, title, lines, fill="tint", line="fpga", x=24, w=342):
        f.rect(x, y, w, h, fill, line)
        f.text(x + 24, y + 30, title, 19, True)
        for i, s in enumerate(lines):
            f.text(x + 24, y + 54 + 22 * i, s)
        if n:
            f.badge(x + 2, y + 2, n)

    box(24, 80, "1", "Host: DNA reads", ("FASTQ file, packed by 32 threads",), "host", "hostln")
    f.arrow(52, 108, 52, 234, "limit", 9, 14)
    f.rect(84, 116, 282, 108, "limbg", "limit", 8, 2)
    f.text(98, 142, "PCIe: speed limit today", 18, True)
    f.text(98, 167, "The FPGA waited for input", 16.5)
    f.text(98, 189, "47 % of its time (8 million", 16.5)
    f.text(98, 211, "read pairs, 16 GB index).", 16.5)
    # outline of the chip with a notch: the DDR4 memory is on the card, not in the chip
    f.o.append(f'<path d="M20 238H370a12 12 0 0 1 12 12V500a12 12 0 0 1 -12 12H224a12 12 0 0 0 -12 12V722a12 12 0 0 0 12 12'
               f'H370a12 12 0 0 1 12 12V898a12 12 0 0 1 -12 12H20a12 12 0 0 1 -12 -12V250a12 12 0 0 1 12 -12Z" '
               f'fill="{t["region"]}" stroke="{t["fpga"]}" stroke-width="2"/>')
    f.text(24, 266, "ReadRacer on the FPGA, 250 MHz", 19, True)
    box(286, 66, "2", "Input ring", ("2 MiB",))
    f.arrow(195, 354, 195, 376)
    box(378, 118, "3", "Cut and hash", ("35-letter k-mers,", "31-letter", "minimizers"))
    f.text(200, 444, "16 lanes", 17, True)
    f.copies(200, 456, 8, 2)
    f.arrow(112, 498, 112, 526)
    box(528, 190, "4", "Look up", ("up to 256", "lookups in", "flight at once"), w=176)
    f.text(48, 678, "4 lookup", 17, True)
    f.text(48, 699, "engines", 17, True)
    f.rect(258, 528, 124, 190, "bg", "fpga")
    for i in range(4):
        y = 540 + 27 * i
        f.rect(168, y, 22, 22, "fpga", r=3)
        f.arrow(193, y + 11, 270, y + 11, both=True, head=6, sw=2)
        f.rect(273, y, 94, 22, "tint", "fpga", 4)
    f.text(320, 670, "16 GB table", 17, True, mid=True)
    f.text(320, 690, "on 4 DDR4", 16, mid=True)
    f.text(320, 709, "channels", 16, mid=True)
    f.arrow(112, 720, 112, 742)
    box(744, 72, "5", "Vote", ("over the taxonomy tree",))
    f.text(270, 764, "8 engines", 17, True)
    f.copies(270, 772, 4, 2)
    f.arrow(195, 818, 195, 834)
    box(836, 62, "6", "Output ring", ("1 MiB",))
    f.arrow(52, 912, 52, 944)
    f.text(72, 936, "PCIe", 18, True)
    box(946, 66, None, "Host: result", ("one line for each read pair",), "host", "hostln")
    f.copies(24, 1023, 1, 1)
    f.text(46, 1036, "one copy of a unit; all copies work at once", 16)
    return f


def figures():
    return {f"read_path{kind}_{name}.svg": str(draw(t)) for name, t in THEMES.items() for kind, draw in (("", wide), ("_narrow", narrow))}


def chunks(png):
    i, out = 8, []
    while i < len(png):
        n, = struct.unpack(">I", png[i:i + 4])
        out.append((png[i + 4:i + 8], png[i + 8:i + 8 + n]))
        i += 12 + n
    return out


def stamp(svg, parts):
    pixels = hashlib.sha256(b"".join(v for k, v in parts if k in (b"IHDR", b"IDAT"))).hexdigest()
    return b"tEXt", f"read_path\0svg {hashlib.sha256(svg.encode()).hexdigest()} pixels {pixels}".encode()


def write_png(path, svg):
    chrome = next(filter(None, map(shutil.which, ("google-chrome", "chromium", "chromium-browser"))), None) or sys.exit("no Chrome or Chromium found")
    w, h = (int(svg.split(f' {k}="')[1].split('"')[0]) for k in ("width", "height"))
    with tempfile.TemporaryDirectory() as tmp:
        page, shot = Path(tmp, "p.html"), Path(tmp, "p.png")
        page.write_text(f"<!doctype html><meta charset=utf-8><style>body{{margin:0}}svg{{display:block}}</style>{svg}")
        subprocess.run([chrome, "--headless", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={tmp}/profile", f"--force-device-scale-factor={1200 / w}",
                        f"--window-size={w},{h}", f"--screenshot={shot}", page.as_uri()], check=True, capture_output=True, timeout=120)
        parts = [c for c in chunks(shot.read_bytes()) if c[0] in (b"IHDR", b"IDAT", b"IEND")]
    parts.insert(1, stamp(svg, parts))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"".join(struct.pack(">I", len(v)) + k + v + struct.pack(">I", zlib.crc32(k + v)) for k, v in parts))


def main(argv):
    here = Path(__file__).parent
    figs, png = figures(), here / "read_path.png"
    if argv == ["--check"]:
        bad = [n for n, svg in figs.items() if not (here / n).exists() or (here / n).read_text() != svg]
        parts = chunks(png.read_bytes()) if png.exists() else []
        if not parts or stamp(figs["read_path_light.svg"], parts) not in parts:
            bad.append(png.name)
        if bad:
            sys.exit("CHECK FAILED, not what make_figure.py draws: " + ", ".join(bad))
        return print("FIGURE OK (four SVGs, read_path.png)")
    if argv == ["--png"]:
        return write_png(png, figs["read_path_light.svg"])
    if argv[1:] or argv and argv[0].startswith("-"):
        sys.exit(__doc__)
    for n, svg in figs.items():
        Path(argv[0] if argv else here, n).write_text(svg)


if __name__ == "__main__":
    main(sys.argv[1:])
