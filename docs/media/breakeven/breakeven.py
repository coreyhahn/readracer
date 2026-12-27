#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The "when is it worth it?" chart of the kmer core. Standard library only.

    breakeven.py                    write breakeven.svg and README.md from the committed measurements
    breakeven.py --png [BROWSER]    the same, then render breakeven.png (1200 px wide) with a headless Chrome or Chromium
    breakeven.py --check            write nothing; exit 1 if the SVG, the PNG or README.md no longer matches the data

The PNG carries the sha256 of the SVG it was rendered from and of its own pixels, so --check needs no browser.
Model: time(N) = fixed + N x (time for 8,000,000 pairs / 8,000,000). Only N = 8,000,000 was measured.
"""
import argparse
import csv
import hashlib
import re
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
CORE = HERE.parents[2]
CPU = CORE / "evidence/gate2/t16/2026-12-23_cpu_baseline_paused/runs.csv"
FIGS = CORE / "evidence/gate3/figures/figures.csv"
PREP = CORE / "evidence/gate3/prep/first_use.txt"
HEAD = "hmp_mock_8M_main_paired."
PAIRS = 8_000_000
SVG, PNG, README = HERE / "breakeven.svg", HERE / "breakeven.png", HERE / "README.md"
TITLE = ["Only big jobs repay the set-up: the", "card\u2019s first run would overtake Kraken 2", "at roughly 100 million read pairs"]


def need(ok, what):
    if not ok:
        sys.exit(f"breakeven: {what}")


# ---------------------------------------------------------------- data and model

def data():
    figs = {r["figure"]: r for r in csv.DictReader(FIGS.open())}

    def passes(name):
        return [float(x) for x in figs[name]["passes"].split()]

    rows = [r for r in csv.DictReader(CPU.open())]
    need(all(int(r["sequences"]) == PAIRS and r["quiet"] == "yes" for r in rows), "a Kraken 2 row has another size or was not quiet")
    by = {}
    for r in rows:
        by.setdefault(int(r["threads"]), []).append((float(r["oracle_s"]), float(r["wall_s"])))
    best = min(by, key=lambda t: median(c for c, _ in by[t]))
    text = PREP.read_text()
    prep = [float(x) for x in re.findall(r"^first use, \d+\s+whole process\s+([\d.]+) s", text, re.M)]
    later = [float(x) for x in re.findall(r"^(?:second|third) use, \d+\s+whole process\s+([\d.]+) s", text, re.M)]
    need(len(prep) == 3 and len(later) == 6, "first_use.txt: not three first and six later uses")
    load, = passes(HEAD + "load_s")
    e2e = [PAIRS / x for x in passes(HEAD + "e2e_rate")]
    host = [a + b for a, b in zip(passes(HEAD + "host_start_s"), passes(HEAD + "host_exit_s"))]
    startup = [w - c for c, w in by[best]]
    d = {
        "best": best, "kclass": [c for c, _ in by[best]], "kstart": startup, "kwall": median(w for _, w in by[best]),
        "kstart_all": [w - c for v in by.values() for c, w in v], "kclass_all": [c for v in by.values() for c, _ in v],
        "e2e": e2e, "host": host, "load": load, "prep": prep, "later": later,
        "trace": passes(HEAD + "trace_e2e_s")[0], "readback": median(passes(HEAD + "readback_s")),
        "first8": float(figs["cold.first_with_cache_s"]["median"]), "warm8": float(figs[HEAD + "host_whole_s"]["median"]),
        "later8": float(figs["cold.later_s"]["median"]),
    }
    d["first"] = [p + load for p in prep]
    d["host_mid"] = d["warm8"] - median(e2e)        # so that the lines go through the published medians at 8 M pairs
    # the parts used here must add up to the committed sums
    need(abs(median(d["first"]) + d["warm8"] - d["first8"]) < 0.01, "the parts do not add up to cold.first_with_cache_s")
    need(abs(median(host) - d["host_mid"]) < 0.1, "the parts do not add up to host_whole_s")
    return d


class Line:
    """Seconds for N million pairs: median, fastest and slowest combination of the measured parts."""

    def __init__(self, fixed, per8, host=None, host_mid=0.0):
        self.f = [sum(g(x) for x in fixed) for g in (median, min, max)]
        if host:
            self.f = [a + b for a, b in zip(self.f, (host_mid, min(host), max(host)))]
        self.s = [g(per8) / (PAIRS / 1e6) for g in (median, min, max)]

    def at(self, n, which=0):
        return self.f[which] + n * self.s[which]


def cross(card, kraken, c=0, k=0):
    """Millions of pairs at which the two are level; c and k pick median, fastest or slowest."""
    need(kraken.s[k] > card.s[c], "the card is not faster per pair: the lines do not cross")
    return (card.f[c] - kraken.f[k]) / (kraken.s[k] - card.s[c])


def model(d):
    k = Line([d["kstart"]], d["kclass"])
    first = Line([d["first"]], d["e2e"], d["host"], d["host_mid"])
    warm = Line([], d["e2e"], d["host"], d["host_mid"])
    later = Line([[x + d["load"] for x in d["later"]]], d["e2e"], d["host"], d["host_mid"])
    m = {"kraken": k, "first": first, "warm": warm, "x": cross(first, k), "lo": cross(first, k, 1, 2), "hi": cross(first, k, 2, 1),
         "later_x": cross(later, k), "later_lo": cross(later, k, 1, 2), "later_hi": cross(later, k, 2, 1)}
    need(warm.f[2] < k.f[1] and warm.s[2] < k.s[1], "the loaded card is no longer below Kraken 2 at every size")
    need(95 <= m["x"] < 107, "the title's 'roughly 100 million' no longer fits")
    gap = k.s[0] - first.s[0]
    m["per_second"] = 1 / gap
    m["five"] = (first.f[0] - k.f[0]) / (k.s[0] - d["trace"] / 8)
    m["readback"] = m["x"] + d["readback"] / gap
    kk = [min(d["kclass"]) if c == max(d["kclass"]) else c for c in d["kclass"]]
    m["unbiased"] = cross(first, Line([d["kstart"]], kk))
    return m


# ---------------------------------------------------------------- picture

W, H = 640, 832
X0, X1, Y0, Y1, XMAX, YMAX = 62, 612, 592, 196, 140, 160
CSS = """
.s{fill:#fff}.t{fill:#191919}.u{fill:#666}.g{stroke:#e7e7e7}.a{stroke:#c2c2c2}
.c{stroke:#257de0}.cf{fill:#257de0}.k{stroke:#6b6b6b}.kf{fill:#6b6b6b}.r{stroke:#fff}.i{stroke:#191919}.if{fill:#191919}
@media (prefers-color-scheme:dark){
.s{fill:#191919}.t{fill:#efefef}.u{fill:#9c9c9c}.g{stroke:#303030}.a{stroke:#474747}
.c{stroke:#338ced}.cf{fill:#338ced}.k{stroke:#a6a6a6}.kf{fill:#a6a6a6}.r{stroke:#191919}.i{stroke:#efefef}.if{fill:#efefef}}
text{font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Liberation Sans",Arial,sans-serif;font-size:19px}
.h{font-size:28px;font-weight:700}.b{font-weight:600}
.l{fill:none;stroke-width:3;stroke-linecap:butt}.d{stroke-dasharray:9 6}.w{opacity:.14}
"""


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def px(n):
    return X0 + n / XMAX * (X1 - X0)


def py(s):
    return Y0 - s / YMAX * (Y0 - Y1)


def alt(d, m):
    k, f, w = m["kraken"], m["first"], m["warm"]
    return (f"Line chart of the total time of one run against the number of read pairs, 0 to {XMAX} million. Kraken 2 at {d['best']} threads rises "
            f"steeply, from {k.at(8):.1f} seconds at 8 million pairs to about {k.at(XMAX):.0f} seconds at {XMAX} million. ReadRacer's first run starts at about "
            f"{f.at(8):.0f} seconds and stays nearly flat, about {f.at(XMAX):.0f} seconds at {XMAX} million. The two lines cross at about {m['x']:.0f} million pairs, "
            f"range {m['lo']:.0f} to {m['hi']:.0f} million. With the index already loaded ReadRacer stays below Kraken 2 at every size, {w.at(8):.1f} seconds at "
            f"8 million pairs. Everything beyond 8 million pairs is dashed: extrapolated, not measured.")


def svg(d, m):
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-labelledby="t d">',
         "<!-- SPDX-License-Identifier: Apache-2.0. Written by breakeven.py; do not edit. -->",
         f'<title id="t">{esc(" ".join(TITLE))}</title>', f'<desc id="d">{esc(alt(d, m))}</desc>', f"<style>{CSS}</style>",
         f'<rect class="s" width="{W}" height="{H}" rx="10"/>']

    def text(x, y, s, cls="u", anchor="start"):
        o.append(f'<text class="{cls}" x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}">{esc(s)}</text>')

    def line(x1, y1, x2, y2, cls, width=1):
        o.append(f'<path class="{cls}" fill="none" stroke-width="{width}" d="M{x1:.1f} {y1:.1f}L{x2:.1f} {y2:.1f}"/>')

    for i, s in enumerate(TITLE):
        text(22, 42 + 34 * i, s, "t h")
    text(22, 146, "Seconds from the files to the last output line")

    for s in range(0, YMAX + 1, 40):
        line(X0, py(s), X1, py(s), "a" if s == 0 else "g")
        text(X0 - 9, py(s) + 6, str(s), "u", "end")
    for n in range(0, XMAX + 1, 20):
        text(px(n), Y0 + 27, str(n), "u", "middle")
    text((X0 + X1) / 2, Y0 + 54, "Million read pairs in one run", "u", "middle")

    # what was measured ends at 8 M pairs
    line(px(8), Y0, px(8), py(YMAX), "a", 1.5)
    text(px(8) + 9, py(70), "measured only")
    text(px(8) + 9, py(70) + 23, "up to 8 million")

    lines = (("kraken", "k", "kf"), ("first", "c", "cf"), ("warm", "c", "cf"))
    for name, _, fill in lines:
        ln = m[name]
        pts = [(0, ln.at(0, 1)), (XMAX, ln.at(XMAX, 1)), (XMAX, ln.at(XMAX, 2)), (0, ln.at(0, 2))]
        o.append(f'<path class="{fill} w" d="M' + "L".join(f"{px(a):.1f} {py(b):.1f}" for a, b in pts) + 'Z"/>')
    for name, stroke, _ in lines:
        ln = m[name]
        for a, b, dash in ((0, 8, ""), (8, XMAX, " d")):
            o.append(f'<path class="l {stroke}{dash}" d="M{px(a):.1f} {py(ln.at(a)):.1f}L{px(b):.1f} {py(ln.at(b)):.1f}"/>')

    # the crossing and its range on the axis
    x, y = px(m["x"]), py(m["first"].at(m["x"]))
    line(x, y, x, Y0, "i", 1.5)
    line(px(m["lo"]), Y0, px(m["hi"]), Y0, "i", 6)
    line(px(80), py(132), x - 6, y - 9, "i", 1.5)
    o.append(f'<circle class="if r" stroke-width="2" cx="{x:.1f}" cy="{y:.1f}" r="7"/>')
    text(px(12), py(147), f"Lines cross near {m['x']:.0f} million pairs", "t b")
    text(px(12), py(147) + 24, f"(range {m['lo']:.0f}\u2013{m['hi']:.0f} million, thick bar below)", "t")

    # sizes that were measured: filled = one timed run, hollow = a sum of measured parts
    for s, cls in ((d["kwall"], "kf r"), (d["warm8"], "cf r")):
        o.append(f'<circle class="{cls}" stroke-width="2" cx="{px(8):.1f}" cy="{py(s):.1f}" r="7"/>')
    o.append(f'<circle class="s c" stroke-width="3" cx="{px(8):.1f}" cy="{py(d["first8"]):.1f}" r="6"/>')

    text(px(12), py(101), "ReadRacer, first run", "t b")
    text(px(47), py(31), "Kraken 2, 16 threads".replace("16", str(d["best"])), "t b")
    text(px(23), py(11), "ReadRacer, index already loaded", "t b")

    y = Y0 + 92
    o.append(f'<path class="l i d" d="M22 {y}h46"/>')
    text(78, y + 6, "dashed: extrapolated, not measured", "t")
    y += 30
    o.append(f'<circle class="if" cx="30" cy="{y}" r="6"/><circle class="s i" stroke-width="2.5" cx="336" cy="{y}" r="6"/>')
    text(46, y + 6, "measured (median of 3)")
    text(352, y + 6, "sum of measured parts")
    y += 30
    o.append(f'<rect class="if w" x="22" y="{y - 8}" width="46" height="16"/>')
    text(78, y + 6, "range between fastest and slowest runs")
    text(22, y + 40, "Not counted: programming the card, writing the")
    text(22, y + 64, "taxonomy, reading the table back to check it.")
    o.append("</svg>")
    return "\n".join(o) + "\n"


# ---------------------------------------------------------------- README.md

def snippet(d, m):
    return (f'<img src="docs/media/breakeven/breakeven.svg" width="640" alt="{esc(alt(d, m))}">\n\n'
            f"**{' '.join(TITLE)}** (**derived, provisional**; about {m['x']:.0f} million, range {m['lo']:.0f}\u2013{m['hi']:.0f} million). Everything beyond 8 million pairs is\n"
            "extrapolated at a constant rate, not measured. With the index already loaded the card is ahead at every size. Not counted: programming the card, the\n"
            "taxonomy and control-register writes, the readback check. [Data, assumptions and limits](docs/media/breakeven/README.md).\n")


def readme(d, m):
    k, f, w = m["kraken"], m["first"], m["warm"]

    def row(name, ln, what):
        return f"| {name} | {ln.f[0]:.2f} ({ln.f[1]:.2f}\u2013{ln.f[2]:.2f}) | {ln.s[0]:.4f} ({ln.s[1]:.4f}\u2013{ln.s[2]:.4f}) | {what} |"

    sizes = "\n".join(f"| {n}{' (measured size)' if n == 8 else ', extrapolated'} | {k.at(n):.1f} | {f.at(n):.1f} | {w.at(n):.1f} |" for n in (8, 40, 80, 100, 120, 140))
    return f"""<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Written by breakeven.py from the committed measurements. Do not edit by hand. -->
# When is ReadRacer worth it?

![{alt(d, m)}](breakeven.svg)

**Caption.** {' '.join(TITLE)}: about {m['x']:.0f} million, range {m['lo']:.0f}\u2013{m['hi']:.0f} million (**derived, provisional**). Everything beyond 8 million
pairs is extrapolated at a constant rate, not measured. With the index already loaded the card is ahead at every size.

**Alt text.** {alt(d, m)}

## The numbers behind the lines

Time = fixed part + pairs \u00d7 time per pair. Median (minimum\u2013maximum); the lines go through the published medians at 8 million pairs. Read set `hmp_mock`, first 8,000,000 pairs; Standard-16 index; index and reads already in memory.

| Line | Fixed, s | Seconds per million pairs | Fixed part is |
|---|---:|---:|---|
{row(f"Kraken 2, {d['best']} threads", k, "wall time minus Kraken 2's own classification time: start and index load")}
{row("Card, first run", f, f"preparing and hashing the index ({median(d['prep']):.1f} s), table transfer ({d['load']:.1f} s), host program's start and exit ({d['host_mid']:.2f} s)")}
{row("Card, index already loaded", w, "host program's start and exit")}

| Million pairs | Kraken 2, s | Card, first run, s | Card, index loaded, s |
|---:|---:|---:|---:|
{sizes}

**The crossing.** ({f.f[0]:.2f} \u2212 {k.f[0]:.2f}) \u00f7 ({k.s[0]:.4f} \u2212 {f.s[0]:.4f}) = **{m['x']:.1f} million pairs**. The low end, {m['lo']:.1f}, takes the card's fastest parts and Kraken 2's slowest;
the high end, {m['hi']:.1f}, the reverse. This is the spread of three runs each, not a confidence interval. With the index loaded there is no crossing: the
card's fixed part and its time per pair are both smaller than Kraken 2's, in the worst combination too.

**Is Kraken 2's start-up separated correctly?** Yes, as far as the data can show. Its clock starts after the index load and stops after the last read.
Wall time minus that clock is {min(d['kstart_all']):.2f}\u2013{max(d['kstart_all']):.2f} s in all 15 repetitions, while the classification itself takes {min(d['kclass_all']):.0f} to {max(d['kclass_all']):.0f} s, so the fixed part does not grow with the length of the run.

## What to keep in mind

- **One size was measured, 8 million pairs.** The straight lines assume that both rates hold at every size. No run near the crossing was made; it lies
  {m['x'] / 8:.0f} times beyond the largest one.
- **No first run was timed as a whole.** Its point is a sum of measured parts. The preparation was timed on a busy host (**provisional**).
- **Not in the sum:** programming the card; the taxonomy and control-register writes after the table transfer (not measured); the readback check of the
  table. Each second they take moves the crossing up by {m['per_second']:.1f} million pairs. With the {d['readback']:.1f} s readback it would be {m['readback']:.0f} million.
- **The card writes four of Kraken 2's five output columns here.** With all five (one pass, {d['trace']:.2f} s for 8 million pairs) the crossing would be near {m['five']:.0f} million, outside the drawn range.
- The slowest of Kraken 2's three repetitions ran beside another process. With it as fast as the fastest the crossing would be {m['unbiased']:.0f} million.
- **The reads are assumed to be in memory.** {m['x']:.0f} million pairs of this kind are about {m['x'] * 4.3 / 8:.0f} GB of FASTQ. A disk that delivers them more slowly than the
  card takes them removes part or all of the gain.
- **A later run without hashing is not drawn.** Its sum is {d['later8']:.1f} s at 8 million pairs, inside Kraken 2's own range there, which would put the crossing at about
  {m['later_x']:.0f} million ({m['later_lo']:.1f}\u2013{m['later_hi']:.1f}). No shipped command does such a run, and the unmeasured writes could decide it either way, so the data show no win and no crossing.
- **Linear axes on purpose.** On logarithmic axes the straight lines bend, and 8 and 100 million look close together. Here the measured part is as small as it is.

## Files

`breakeven.py` (standard library only) writes `breakeven.svg` and this page; with `--png` it also renders `breakeven.png` with a headless Chrome or Chromium.
`breakeven.py --check` fails when the SVG, the PNG or this page no longer matches the data:
`evidence/gate2/t16/2026-12-23_cpu_baseline_paused/runs.csv`, `evidence/gate3/figures/figures.csv` and `evidence/gate3/prep/first_use.txt`.
The SVG follows the reader's light or dark setting and brings its own background.
"""


# ---------------------------------------------------------------- PNG

def chunks(b):
    need(b[:8] == b"\x89PNG\r\n\x1a\n", "breakeven.png is no PNG")
    i, out = 8, []
    while i < len(b):
        n, = struct.unpack(">I", b[i:i + 4])
        out.append((b[i + 4:i + 8], b[i + 8:i + 8 + n]))
        i += 12 + n
    return out


def stamp(ch, svg_text):
    pixels = hashlib.sha256(b"".join(v for t, v in ch if t in (b"IHDR", b"IDAT"))).hexdigest()
    return f"breakeven\0svg {hashlib.sha256(svg_text.encode()).hexdigest()} pixels {pixels}".encode()


def render(browser, svg_text):
    with tempfile.TemporaryDirectory(dir=Path.home()) as t:
        shot = Path(t) / "shot.png"
        subprocess.run([browser, "--headless", "--disable-gpu", "--hide-scrollbars", "--default-background-color=00000000", f"--user-data-dir={t}/profile",
                        f"--force-device-scale-factor={1200 / W}", f"--window-size={W},{H}", f"--screenshot={shot}", SVG.as_uri()],
                       check=True, stderr=subprocess.DEVNULL, timeout=120)
        ch = [c for c in chunks(shot.read_bytes()) if c[0] in (b"IHDR", b"IDAT", b"IEND")]
    ch.insert(1, (b"tEXt", stamp(ch, svg_text)))
    PNG.write_bytes(b"\x89PNG\r\n\x1a\n" + b"".join(struct.pack(">I", len(v)) + t + v + struct.pack(">I", zlib.crc32(t + v)) for t, v in ch))


def check(want_svg, want_readme):
    bad = [p.name for p, want in ((SVG, want_svg), (README, want_readme)) if not p.exists() or p.read_text() != want]
    ch = chunks(PNG.read_bytes()) if PNG.exists() else []
    if not ch or struct.unpack(">I", ch[0][1][:4])[0] != 1200 or (b"tEXt", stamp(ch, want_svg)) not in ch:
        bad.append(PNG.name)
    need(not bad, "no longer matches the data: " + ", ".join(bad))
    print("breakeven: SVG, PNG and README.md match the data")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--png", nargs="?", const="google-chrome", metavar="BROWSER")
    g.add_argument("--snippet", action="store_true", help="print the text for the core's README")
    a = ap.parse_args()
    d = data()
    m = model(d)
    if a.snippet:
        return print(snippet(d, m), end="")
    s, r = svg(d, m), readme(d, m)
    if a.check:
        return check(s, r)
    SVG.write_text(s)
    README.write_text(r)
    if a.png:
        render(a.png, s)
    print(f"crossing {m['x']:.1f} M pairs ({m['lo']:.1f}-{m['hi']:.1f})" + ("" if a.png else "; breakeven.png not rendered (--png)"))


if __name__ == "__main__":
    main()
