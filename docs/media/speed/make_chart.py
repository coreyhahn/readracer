#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Headline chart of the kmer core: the card against Kraken 2 on the same host.

Every number comes from evidence/gate3/figures/figures.csv and the host.txt of the Kraken 2
baseline. Standard library only; --png also needs a Chrome or Chromium to turn the SVG into pixels.

  make_chart.py          write speed.svg and README.md
  make_chart.py --png    write speed.png (1200 px wide) from the SVG
  make_chart.py --check  exit 1 if the SVG, the README or the PNG no longer matches the data
"""
import argparse
import csv
import hashlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
CORE = HERE.parents[2]
FIGURES = CORE / "evidence/gate3/figures/figures.csv"
SVG, PNG, README = HERE / "speed.svg", HERE / "speed.png", HERE / "README.md"
CARD = "hmp_mock_8M_main_paired"
WORDS = {3: "three"}
W, PNG_W = 640, 1200          # viewBox width, PNG width
X0, X1, XMAX = 122, 616, 28.0  # plot area; XMAX in million pairs/s
ROW = 32


def need(ok, message):
    if not ok:
        sys.exit("make_chart: " + message)


def load():
    with FIGURES.open(newline="") as f:
        rows = {r["figure"]: r for r in csv.DictReader(f)}

    def get(name, unit, label):
        need(name in rows, f"no row {name}")
        r = rows[name]
        need((r["unit"], r["label"]) == (unit, label), f"{name}: unit or label changed")
        return r

    def three(r, scale=1.0):
        return tuple(float(r[k]) / scale for k in ("median", "min", "max"))

    card_row = get(CARD + ".e2e_rate", "pairs/s", "silicon")
    cpu_rows = {int(m[1]): get(m[0], "pairs/s", "lab")
                for m in (re.fullmatch(r"cpu\.t(\d+)\.rate", k) for k in rows) if m}
    for r in cpu_rows.values():
        for key in ("read_set", "cut", "paired", "index", "hash_k2d_sha256", "n"):
            need(r[key] == card_row[key], f"{r['figure']}: {key} is not the card's")
    card, cpu = three(card_row, 1e6), {t: three(cpu_rows[t], 1e6) for t in sorted(cpu_rows)}
    best = max(cpu, key=lambda t: cpu[t][0])
    ratio = three(get("ratio.card_vs_cpu_best", "ratio", "derived"))
    again = (card[0] / cpu[best][0], card[1] / cpu[best][2], card[2] / cpu[best][1])
    need(all(abs(a / b - 1) < 1e-6 for a, b in zip(ratio, again)), "the ratio row is not card / best Kraken 2")
    need(card[2] < XMAX, "the card's range leaves the axis")

    host = next(iter(cpu_rows.values()))["session"]
    text = (CORE / "evidence/gate2/t16" / host / "host.txt").read_text()
    cpu_name = re.search(r"^cpu: (.+?) @", text, re.M)[1].replace("(R)", "").replace(" CPU", "")
    return {
        "card": card, "cpu": cpu, "best": best, "ratio": ratio,
        "unbiased": three(get("ratio.card_vs_cpu_best_unbiased", "ratio", "derived"))[0],
        "ratio48": three(get("ratio.card_vs_cpu_48", "ratio", "derived")),
        "col5": three(get("ratio.trace_vs_cpu_best", "ratio", "derived"))[0],
        "first": three(get("cold.first_with_cache_s", "s", "derived, provisional"))[0],
        "wall": three(get(f"cpu.t{best}.wall_s", "s", "lab"))[0],
        "n": WORDS[int(card_row["n"])], "host_threads": card_row["host_threads"],
        "reads": card_row["read_set"], "pairs": f"{int(card_row['cut'].removeprefix('first_')):,}",
        "index": card_row["index"].split()[1],
        "cpu_name": cpu_name, "nproc": re.search(r"^nproc: (\d+)", text, re.M)[1],
    }


def rng(v, d):
    return f"{v[1]:.{d}f}–{v[2]:.{d}f}"


def notes(d):
    return [
        f"Card: silicon. One BCU-1525 (VU9P) with {d['host_threads']} host threads.",
        f"Kraken 2: lab. Same host, {d['cpu_name']}, {d['nproc']} threads.",
        f"Reads: {d['reads']}, first {d['pairs']} pairs. {d['index']} index.",
        "Index already loaded; its loading is in neither rate. A first run from",
        f"the files on: card about {d['first']:.0f} s, Kraken 2 {d['wall']:.1f} s (derived, provisional).",
        "Classifications only: Kraken 2 also writes column 5. With column 5",
        f"on the card too, the ratio is about {d['col5']:.1f}× (one pass).",
        f"One {d['best']}-thread run shared the host with another job; had it been as",
        f"fast as the fastest of the {d['n']}, the ratio would be {d['unbiased']:.1f}×.",
    ]


STYLE = """
  svg { color-scheme: light dark; --surface: #ffffff; --ink: #191919; --ink2: #595959; --grid: #e7e7e7;
        --axis: #c2c2c2; --card: #257de0; --cpu: #8a8a8a; }
  @media (prefers-color-scheme: dark) {
    svg { --surface: #191919; --ink: #efefef; --ink2: #b0b0b0; --grid: #303030; --axis: #5a5a5a;
          --card: #338ced; --cpu: #8f8f8f; }
  }
  text { font-family: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
         font-size: 17px; fill: var(--ink); }
  .halo { paint-order: stroke; stroke: var(--surface); stroke-width: 6px; stroke-linejoin: round; }
  .title { font-size: 22px; font-weight: 650; }
  .strong { font-weight: 650; }
  .soft { fill: var(--ink2); }
  .note { font-size: 15.5px; fill: var(--ink2); }
  .hero { font-size: 92px; font-weight: 700; }
  .grid { stroke: var(--grid); }
  .axis { stroke: var(--axis); }
  .range { stroke: var(--ink); stroke-width: 2; fill: none; }
  .card { fill: var(--card); }
  .cpu { fill: var(--cpu); }
"""


def make_svg(d):
    def x(v):
        return X0 + v / XMAX * (X1 - X0)

    def text(tx, y, s, cls="", anchor="start"):
        a = "" if anchor == "start" else f' text-anchor="{anchor}"'
        out.append(f'<text x="{tx:g}" y="{y:g}" class="{cls}"{a}>{escape(s)}</text>')

    def bar(v, y, h, cls, name, digits):
        w = x(v[0]) - X0
        r = min(4, w / 2)
        out.append(f'<path class="{cls}" d="M{X0} {y}h{w - r:.2f}q{r:.2f} 0 {r:.2f} {r:.2f}v{h - 2 * r:.2f}'
                   f'q0 {r:.2f} {-r:.2f} {r:.2f}H{X0}z"><title>{escape(name)}: {v[0]:.{digits}f} '
                   f'({rng(v, digits)}) M pairs/s</title></path>')
        a, b, m, c = x(v[1]), x(v[2]), y + h / 2, h / 4
        out.append(f'<path class="range" d="M{a:.2f} {m:g}H{b:.2f}M{a:.2f} {m - c:g}v{2 * c:g}M{b:.2f} {m - c:g}v{2 * c:g}"/>')
        return b

    out = []
    y_card, y_cpu = 130, 206
    y_axis = y_cpu + ROW * len(d["cpu"]) + 4
    y_notes = y_axis + 62
    height = y_notes + 21 * (len(notes(d)) - 1) + 22

    out.append(f'<rect x="0.5" y="0.5" width="{W - 1}" height="{height - 1}" rx="8" fill="var(--surface)" class="axis"/>')
    text(24, 42, "ReadRacer: Kraken 2’s classification on an FPGA", "title")
    text(24, 70, f"Million read pairs per second: median, and range of {d['n']} runs", "soft")
    for v in range(0, int(XMAX) + 1, 5):
        out.append(f'<path class="{"grid" if v else "axis"}" d="M{x(v):.2f} {y_card - 6}V{y_axis}"/>')
        text(round(x(v), 2), y_axis + 20, str(v), "soft", "middle")

    out.append(f'<text x="{X0}" y="{y_card - 12}" class="halo"><tspan class="strong">{d["card"][0]:.2f}</tspan>'
               f'<tspan class="soft"> ({rng(d["card"], 2)})</tspan></text>')
    text(X0 - 10, y_card + 18, "ReadRacer", "strong", "end")
    bar(d["card"], y_card, 24, "card", "ReadRacer", 2)

    text(24, y_cpu - 14, "Kraken 2, same host", "strong halo")
    for i, (t, v) in enumerate(d["cpu"].items()):
        y = y_cpu + ROW * i
        text(X0 - 10, y + 17, f"{t} thread" + ("s" if t > 1 else ""), "strong" if t == d["best"] else "", "end")
        end = bar(v, y, 22, "cpu", f"Kraken 2, {t} threads", 3)
        out.append(f'<text x="{end + 9:.2f}" y="{y + 17}" class="halo"><tspan class="strong">{v[0]:.3f}</tspan>'
                   f'<tspan class="soft"> ({rng(v, 3)}){" best" if t == d["best"] else ""}</tspan></text>')

    mid = 492
    text(mid, y_cpu + 72, f"{d['ratio'][0]:.0f}×", "hero halo", "middle")
    text(mid, y_cpu + 104, "Kraken 2’s best median", "strong halo", "middle")
    text(mid, y_cpu + 127, f"{d['ratio'][0]:.1f}× (range {rng(d['ratio'], 1)}×)", "soft halo", "middle")

    out.append(f'<path class="grid" d="M24 {y_notes - 26}H{X1}"/>')
    for i, line in enumerate(notes(d)):
        text(24, y_notes + 21 * i, line, "note")
    body = "\n".join(out)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {height}" width="{W}" height="{height}" '
            f'role="img" aria-labelledby="t d">\n<!-- SPDX-License-Identifier: Apache-2.0. Written by make_chart.py; do not edit. -->\n'
            f'<title id="t">ReadRacer, Kraken 2’s read classification on an FPGA: {d["ratio"][0]:.0f}×</title>\n'
            f'<desc id="d">{escape(alt(d))}</desc>\n<style>{STYLE}</style>\n{body}\n</svg>\n')


def alt(d):
    cpu = ", ".join(f"{v[0]:.3f} with {t}" for t, v in d["cpu"].items())
    return (f"Bar chart of read classification speed in million read pairs per second. ReadRacer, on one FPGA card, reaches {d['card'][0]:.2f} "
            f"(range {rng(d['card'], 2)}). Kraken 2 on the same host reaches {cpu} threads. ReadRacer is {d['ratio'][0]:.0f} times "
            f"as fast as Kraken 2’s best median, with the index already loaded and classifications only.")


def caption(d):
    b = d["best"]
    return (
        f"**{d['ratio'][0]:.0f} × Kraken 2's best median on the same host, once the index is loaded.** "
        f"ReadRacer: {d['card'][0]:.2f} M read pairs/s ({rng(d['card'], 2)}), FASTQ in to calls out, {d['host_threads']} host threads (**silicon**). "
        f"Kraken 2: {d['cpu'][b][0]:.3f} M ({rng(d['cpu'][b], 3)}) at {b} threads, its fastest setting (**lab**, {d['cpu_name']}, {d['nproc']} threads). "
        f"Medians and ranges of {d['n']} runs; `{d['reads']}`, first {d['pairs']} pairs, {d['index']} index. "
        f"Ratio {d['ratio'][0]:.1f} × ({rng(d['ratio'], 1)}) (**derived**); against {max(d['cpu'])} threads {d['ratio48'][0]:.1f} × ({rng(d['ratio48'], 1)}). "
        f"Loading the index is in neither rate: for a first run from the files on, Kraken 2 is faster ({d['wall']:.1f} s against about "
        f"{d['first']:.0f} s for the card, **derived, provisional**). "
        f"The card's timed passes write classifications only (columns 1–4); Kraken 2 also writes column 5, and with it the card is at about "
        f"{d['col5']:.1f} × (one pass). "
        f"The slowest {b}-thread run shared the host with another job; had it been as fast as the fastest, the ratio would be {d['unbiased']:.1f} ×.")


def make_readme(d):
    return f"""<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Written by make_chart.py; do not edit. -->
# ReadRacer speed chart

`speed.svg` is for the README and follows the reader's light or dark theme. `speed.png` ({PNG_W} px wide, light) is for posts.

![{alt(d)}](speed.svg)

## Alt text

{alt(d)}

## Caption

{caption(d)}

## Make and check

From the top directory, with Python 3.9 or later:

```
python3 docs/media/speed/make_chart.py          # the SVG and this file
python3 docs/media/speed/make_chart.py --png    # the PNG, from the SVG; needs Chrome or Chromium
python3 docs/media/speed/make_chart.py --check  # fails if any of the three no longer matches the data
```

The numbers come from `evidence/gate3/figures/figures.csv` (`sw/km_report.py --check` compares that file with the runs) and the
host's CPU from the `host.txt` of the Kraken 2 baseline. The PNG carries the SVG's sha256 and one of its own pixel data; `--check` compares both.
"""


def chunks(png):
    need(png[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG")
    pos = 8
    while pos < len(png):
        size = struct.unpack(">I", png[pos:pos + 4])[0]
        yield png[pos + 4:pos + 8], png[pos + 8:pos + 8 + size]
        pos += 12 + size


def stamp(svg, parts):
    pixels = b"".join(data for kind, data in parts if kind == b"IDAT")
    return (b"Source\0speed.svg sha256=" + hashlib.sha256(svg).hexdigest().encode()
            + b" pixels sha256=" + hashlib.sha256(pixels).hexdigest().encode())


def write_png():
    chrome = next(filter(None, map(shutil.which, ("google-chrome", "chromium", "chromium-browser"))), None)
    need(chrome, "no Chrome or Chromium found")
    svg = SVG.read_bytes()
    height = int(re.search(rb'height="(\d+)"', svg)[1])
    with tempfile.TemporaryDirectory() as tmp:
        page, shot = Path(tmp, "p.html"), Path(tmp, "p.png")
        page.write_bytes(b"<!doctype html><meta charset=utf-8><style>body{margin:0}svg{display:block}</style>" + svg)
        subprocess.run([chrome, "--headless", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={tmp}/profile",
                        f"--force-device-scale-factor={PNG_W / W}", f"--window-size={W},{height}",
                        "--blink-settings=preferredColorScheme=1", f"--screenshot={shot}", page.as_uri()],
                       check=True, capture_output=True, timeout=120)
        parts = [c for c in chunks(shot.read_bytes()) if c[0] in (b"IHDR", b"PLTE", b"tRNS", b"sRGB", b"IDAT", b"IEND")]
    parts.insert(1, (b"tEXt", stamp(svg, parts)))
    PNG.write_bytes(b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(b)) + k + b + struct.pack(">I", zlib.crc32(k + b)) for k, b in parts))


def check(svg, readme):
    bad = [p.name for p, want in ((SVG, svg), (README, readme)) if not p.exists() or p.read_bytes() != want]
    parts = list(chunks(PNG.read_bytes())) if PNG.exists() else []
    if (b"tEXt", stamp(svg, parts)) not in parts or struct.unpack(">I", parts[0][1][:4])[0] != PNG_W:
        bad.append(PNG.name)
    need(not bad, "CHECK FAILED, not what the data gives: " + ", ".join(bad))
    print("CHART OK (speed.svg, README.md, speed.png)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--png", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = ap.parse_args()
    data = load()
    svg, readme = make_svg(data).encode(), make_readme(data).encode()
    if args.check:
        check(svg, readme)
    elif args.png:
        need(SVG.exists() and SVG.read_bytes() == svg, "speed.svg is stale; run without --png first")
        write_png()
    else:
        SVG.write_bytes(svg)
        README.write_bytes(readme)


if __name__ == "__main__":
    main()
