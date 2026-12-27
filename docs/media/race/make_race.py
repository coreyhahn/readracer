#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The race animation, drawn from the committed measurements.

    make_race.py            write race.svg and README.md of this directory
    make_race.py --check    recompute both and compare; also check that race.gif was made from this race.svg and runs as long.
                            Writes nothing. Exit 0: "RACE OK"; 1: a difference, named.

Standard library only. race.gif is made from race.svg by render_gif.py (needs a browser)."""
import csv
import hashlib
import re
import sys
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
EVID = HERE.parents[2] / "evidence"
FIGURES = EVID / "gate3/figures/figures.csv"
CPU_RUNS = EVID / "gate2/t16/2026-12-23_cpu_baseline_paused/runs.csv"
CARD_RUNS = EVID / "gate2/t14/2026-12-25_p6_main_1m/runs.csv"
KEY = "hmp_mock_8M_main_paired"

PRE, HOLD = 1.0, 5.0                        # seconds before the start and after Kraken 2's finish
X0, X1 = 50, 1120                           # start and finish line
W, H = 1200, 662


def rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load():
    fig = {r["figure"]: r for r in rows(FIGURES)}
    cpu_rate = {int(m[1]): float(r["median"]) for k, r in fig.items() if (m := re.fullmatch(r"cpu\.t(\d+)\.rate", k))}
    threads = max(cpu_rate, key=cpu_rate.get)
    cpu = [r for r in rows(CPU_RUNS) if int(r["threads"]) == threads]
    card = [r for r in rows(CARD_RUNS) if r["run_id"] == KEY and r["trace"] == "0"]
    n = {int(r["sequences"]) for r in cpu} | {int(r["fragments"]) for r in card}
    if len(n) != 1 or len(cpu) != 3 or len(card) != 3:
        sys.exit("REFUSED: expected three runs a side of one read count")
    d = {"n": n.pop(), "threads": threads, "settings": len(cpu_rate), "host_threads": int(card[0]["host_threads"]),
         "tk": median(float(r["oracle_s"]) for r in cpu), "tc": median(float(r["e2e_s"]) for r in card),
         "cold": float(fig[f"cpu.t{threads}.wall_s"]["median"])}
    r = fig["ratio.card_vs_cpu_best"]
    d["ratio"], d["rmin"], d["rmax"] = (float(r[k]) for k in ("median", "min", "max"))
    d["unbiased"] = float(fig["ratio.card_vs_cpu_best_unbiased"]["median"])
    d["col5"] = float(fig["ratio.trace_vs_cpu_best"]["median"])
    d["rk"], d["rc"] = cpu_rate[threads], float(fig[KEY + ".e2e_rate"]["median"])
    # the times of the runs and the published rates must be the same measurement
    for what, a, b in (("Kraken 2 rate", d["n"] / d["tk"], d["rk"]), ("card rate", d["n"] / d["tc"], d["rc"]),
                       ("ratio", d["tk"] / d["tc"], d["ratio"])):
        if abs(a / b - 1) > 1e-6:
            sys.exit(f"REFUSED: {what}: {a} from the runs, {b} in figures.csv")
    return d


def svg(d):
    n, tk, tc, ratio = d["n"], d["tk"], d["tc"], d["ratio"]
    m = n // 10**6
    total = PRE + tk + HOLD
    css, body = [], []

    def pc(t):                              # time after the start -> percent of the loop
        return f"{(PRE + t) / total * 100:.4f}".rstrip("0").rstrip(".") + "%"

    def anim(name, stops):
        css.append(f"@keyframes {name}{{{stops}}}.{name}{{animation:{name} {total:.3f}s linear infinite}}")

    def slide(name, t, dist):               # moves in from -dist, linear, arrives (at 0) at time t
        anim(name, f"0%,{pc(0)}{{transform:translateX({-dist}px)}}{pc(t)},100%{{transform:none}}")

    def strip(name, texts, stops, x, y, size, cls):
        """A column of texts behind a one-line window; without animation the last one shows."""
        h, last = size * 2, len(texts) - 1
        anim(name, stops(h, last))
        css.append(f".{name}{{transform:translateY({-last * h}px)}}")
        t = "".join(f'<text y="{i * h}">{s}</text>' for i, s in enumerate(texts))
        body.append(f'<svg x="{x - 400}" y="{y - size}" width="400" height="{size * 1.35:.0f}" overflow="hidden">'
                    f'<g transform="translate(400 {size})" text-anchor="end" font-size="{size}" class="num {cls}"><g class="{name}">{t}</g></g></svg>')

    def even(t):                            # equal steps from the start to time t
        return lambda h, k: (f"0%{{transform:none}}{pc(0)}{{transform:none;animation-timing-function:steps({k},end)}}"
                             f"{pc(t)},100%{{transform:translateY({-k * h}px)}}")

    def text(x, y, size, s, cls="", extra=""):
        body.append(f'<text x="{x}" y="{y}" font-size="{size}" class="{cls}"{extra}>{s}</text>')

    def beat(name, t0, t1, period, a, b, rest="none"):   # swings between a and b from t0 to t1, else rests
        k = max(2, round((t1 - t0) / period) * 2)
        s = "".join(f"{pc(t0 + (t1 - t0) * i / k)}{{transform:{(a, b)[i % 2]}}}" for i in range(1, k))
        anim(name, f"0%,{pc(t0)}{{transform:{rest}}}{s}{pc(t1)},100%{{transform:{rest}}}")

    def shown(name, spans):                 # visible only in the spans (without animation: the class's own opacity)
        s = "0%{opacity:0}"
        for a, b in spans:
            s += f"{pc(a)}{{opacity:0}}{pc(a + .01)}{{opacity:1}}{pc(b - .01)}{{opacity:1}}{pc(b)}{{opacity:0}}"
        anim(name, s + "100%{opacity:0}")

    def appear(name, t):                    # hidden until t, then stays
        anim(name, f"0%,{pc(t - .01)}{{opacity:0}}{pc(t)},100%{{opacity:1}}")

    # head
    text(50, 56, 36, f"{m} million read pairs: Kraken 2 and ReadRacer", "b")
    text(50, 90, 22, "In real time: one second here is one second measured. Same reads, index and host.", "s")
    text(50, 124, 21, "Replay drawn from measured times, not a recording", "b")
    ticks = int(tk / 0.05)
    strip("clock", [f"{i * 0.05:.2f} s" for i in range(ticks)] + [f"{tk:.2f} s"], even(tk), 1150, 86, 56, "b")
    text(1150, 118, 20, "clock", "s", ' text-anchor="end"')

    def lane(y, name, note, t, colour, label_id):
        body.append(f'<rect x="{X0}" y="{y - 36}" width="16" height="16" rx="4" class="{colour}"/>')
        text(X0 + 26, y - 21, 24, f'<tspan class="b">{name}</tspan><tspan dx="10" font-size="20" class="s">{note}</tspan>', "")
        body.append(f'<g class="{label_id}"><path d="M640 {y - 29}l6 7 12-15" class="tick"/>'
                    f'<text x="668" y="{y - 21}" font-size="24" class="b">{t:.2f} s</text></g>')
        appear(label_id, t)
        body.append(f'<svg x="{X0}" y="{y}" width="{X1 - X0}" height="22"><rect width="100%" height="22" rx="4" class="track"/>'
                    f'<rect width="{X1 - X0}" height="22" rx="4" class="{colour} {label_id}f"/></svg>')
        slide(label_id + "f", t, X1 - X0)
        for i in range(8):                  # chequered finish line
            body.append(f'<rect x="{X1 + (i % 2) * 6 + 1}" y="{y - 13 + i * 6}" width="6" height="6" class="flag"/>')

    # Kraken 2
    ky = 226
    lane(ky, "Kraken 2", f"{d['threads']} threads, the fastest of {d['settings']} settings", tk, "k", "kdone")
    kn = m * 10
    strip("kcount", [f"{i / 10:.1f} M of {m} M pairs" for i in range(kn + 1)], even(tk), X1, ky - 21, 22, "")
    beat("wave", 0, tk, 0.5, "scaleY(1.35)", "scaleY(.6)")
    beat("wave2", 0, tk, 0.5, "scaleY(.6)", "scaleY(1.35)")
    beat("bob", 0, tk, 1.0, "translateY(-3px)", "translateY(3px)")
    arms = ('<path class="wave" d="M-8-9c-14-12-20 2-34-9"/><path class="wave2" d="M-10-3c-14-6-22 5-34-2"/>'
            '<path class="wave" d="M-10 3c-14 6-22-5-34 2"/><path class="wave2" d="M-8 9c-14 12-20-2-34 9"/>')
    body.append(f'<g transform="translate({X1} {ky + 11})"><g class="kdonef"><g class="bob">'
                f'<g class="arm back">{arms}</g><g class="arm">{arms}</g>'
                '<path d="M-14-13C-6-22 18-24 26 0 18 24-6 22-14 13-18 6-18-6-14-13z" class="k ring"/>'
                '<circle cx="8" cy="-7" r="4.5" class="eye"/><circle cx="8" cy="7" r="4.5" class="eye"/>'
                '<circle cx="9.5" cy="-7" r="2" class="pupil"/><circle cx="9.5" cy="7" r="2" class="pupil"/></g></g></g>')

    # the card
    cy = 344
    lane(cy, "ReadRacer", f"(one BCU-1525 card), {d['host_threads']} host threads", tc, "c", "cdone")
    strip("ccount", [f"{i * m / 20:.1f} M of {m} M pairs" for i in range(21)], even(tc), X1, cy - 21, 22, "")
    shown("streak", [(0, tc)])
    shown("nap", [(tc + 1.0, tk)])
    anim("awake", f"0%,{pc(tc + .99)}{{opacity:1}}{pc(tc + 1)},{pc(tk - .01)}{{opacity:0}}{pc(tk)},100%{{opacity:1}}")
    hop = "translateY(-16px)"
    anim("hop", f"0%,{pc(tc)}{{transform:none}}{pc(tc + .15)}{{transform:{hop}}}{pc(tc + .3)}{{transform:none}}"
                f"{pc(tc + .42)}{{transform:translateY(-7px)}}{pc(tc + .54)},100%{{transform:none}}")
    pins = "".join(f'<path d="M{x}-21V21M-21 {x}H21" class="pin"/>' for x in (-9, 0, 9))
    zs = []
    for i in range(3):
        zspan = [(t, min(t + 1.5 - i * .35, tk)) for t in (tc + 1.2 + i * .35 + 1.8 * j for j in range(20)) if t + .3 < tk]
        shown(f"z{i}", zspan)
        zs.append(f'<text x="{26 + i * 11}" y="{-14 - i * 11}" font-size="{15 + i * 3}" class="b off z{i}">z</text>')
    body.append(f'<g transform="translate({X1} {cy + 11})"><g class="cdonef"><g class="off streak"><path d="M-30-17h-70M-44-24h-40M-30 17h-90" class="speed"/></g>'
                f'<g class="hop">{pins}<rect x="-17" y="-17" width="34" height="34" rx="5" class="c ring"/>'
                '<g class="awake"><circle cx="-5" cy="-2" r="4.5" class="eye"/><circle cx="7" cy="-2" r="4.5" class="eye"/>'
                '<circle cx="-3.5" cy="-2" r="2" class="pupil"/><circle cx="8.5" cy="-2" r="2" class="pupil"/></g>'
                f'<path d="M-9-1q4 4 8 0M3-1q4 4 8 0" class="lid off nap"/>{"".join(zs)}</g></g></g>')

    # how often the job fits: a rate comparison, on Kraken 2's time scale
    ly, whole = 426, int(ratio)
    text(50, ly, 22, "How often the job fits into Kraken 2’s time at the card’s measured rate", "b")
    text(50, ly + 28, 20, "Rate comparison: only the first, solid block was run. The pale blocks were not.", "s")

    def laps(h, k):                         # one step per whole job, the last one at Kraken 2's finish
        return (f"0%{{transform:none}}{pc(0)}{{transform:none;animation-timing-function:steps({whole},end)}}"
                f"{pc(whole * tc)},{pc(tk - .001)}{{transform:translateY({-whole * h}px)}}{pc(tk)},100%{{transform:translateY({-k * h}px)}}")
    strip("laps", [f"{i} ×" for i in range(whole + 1)] + [f"{ratio:.1f} ×"], laps, 1150, ly + 28, 50, "b")
    step = (X1 - X0) * tc / tk
    body.append(f'<svg x="{X0}" y="{ly + 46}" width="{X1 - X0}" height="30"><rect width="100%" height="30" class="track" rx="4"/><g>')
    for i in range(whole + 1):
        w = min(step, X1 - X0 - i * step) - 2
        body.append(f'<rect x="{i * step:.2f}" width="{w:.2f}" height="30" rx="4" class="{"c" if i == 0 else "pale"}"/>')
        if i < whole and (i == 0 or (i + 1) % 5 == 0 or i + 1 == whole):
            body.append(f'<text x="{(i + .5) * step - 1:.2f}" y="21.5" font-size="18" text-anchor="middle" class="{"on" if i == 0 else "onpale"}">{i + 1}</text>')
    body.append(f'</g><rect width="{X1 - X0}" height="30" class="track off cover"/></svg>')
    anim("cover", f"0%,{pc(0)}{{opacity:1;transform:none}}{pc(tk)}{{opacity:1;transform:translateX({X1 - X0}px)}}100%{{opacity:1;transform:translateX({X1 - X0}px)}}")

    # conditions
    body.append('<path d="M50 526H1150" class="rule"/>')
    for i, line in enumerate((
            "Index already loaded on both sides; with the loading, a single run is faster on Kraken 2.",
            "Both times include reading the FASTQ, classifying and writing the lines. Medians of three runs a side.",
            f"Classifications only: Kraken 2 also writes column 5. When the card does too, it is about {d['col5']:.1f} × (one pass).",
            f"Ratio over the runs: {d['rmin']:.1f}–{d['rmax']:.1f} ×. Progress within a run is drawn as linear.")):
        text(50, 556 + i * 28, 20, line, "s")

    static = """text{fill:var(--ink)}.s{fill:var(--ink2)}.b{font-weight:650}.num{font-variant-numeric:tabular-nums}
.k{fill:var(--k)}.c{fill:var(--c)}.pale{fill:var(--pale)}.track{fill:var(--track)}.flag{fill:var(--ink)}
.ring{stroke:var(--bg);stroke-width:2}.arm path{fill:none;stroke:var(--k);stroke-width:5;stroke-linecap:round}.back path{stroke:var(--bg);stroke-width:9}
.pin{stroke:var(--ink2);stroke-width:3}.speed{fill:none;stroke:var(--c);stroke-width:3;stroke-linecap:round}
.eye{fill:#fff}.pupil{fill:#191919}.lid{fill:none;stroke:#fff;stroke-width:2.5;stroke-linecap:round}
.tick{fill:none;stroke:var(--ink);stroke-width:3.5;stroke-linecap:round;stroke-linejoin:round}
.rule{stroke:var(--rule)}.on{fill:#fff}.onpale{fill:var(--ink)}.off{opacity:0}"""
    light = "--bg:#fff;--ink:#191919;--ink2:#666;--k:#8c8c8c;--c:#257de0;--pale:#b6d5f8;--track:#efefef;--rule:#c2c2c2"
    dark = "--bg:#191919;--ink:#efefef;--ink2:#9c9c9c;--k:#8c8c8c;--c:#338ced;--pale:#0f4a96;--track:#303030;--rule:#474747"
    moves = "\n".join(c for c in css if c.startswith("@"))
    still = "\n".join(c for c in css if not c.startswith("@"))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-labelledby="t d" font-family="system-ui,-apple-system,'Segoe UI',sans-serif">
<!-- SPDX-License-Identifier: Apache-2.0. Written by make_race.py from the committed measurements; do not edit. -->
<title id="t">Replay: Kraken 2 and ReadRacer classify {m} million read pairs</title>
<desc id="d">{alt(d)}</desc>
<style>
:root{{{light}}}
@media (prefers-color-scheme:dark){{:root{{{dark}}}}}
{static}
{still}
@media (prefers-reduced-motion:no-preference){{
{moves}
}}
</style>
<rect width="{W}" height="{H}" rx="12" fill="var(--bg)"/>
{chr(10).join(body)}
</svg>
"""


def alt(d):
    return (f"Animated replay, drawn from measured times: Kraken 2 at {d['threads']} threads and ReadRacer, on one FPGA card, classify the same {d['n'] // 10**6} million "
            f"read pairs side by side in real time. The card finishes after {d['tc']:.2f} s, Kraken 2 after {d['tk']:.2f} s. At its measured rate the card "
            f"could have done the job {d['ratio']:.1f} times in that time. The index is already loaded on both sides; classifications only.")


def caption(d):
    return (f"*Replay drawn from measured times, not a recording.* {d['n'] // 10**6} M `hmp_mock` read pairs, Standard-16 index, same host: Kraken 2 at "
            f"{d['threads']} threads (the fastest of {d['settings']} settings measured) {d['tk']:.2f} s (**lab**), ReadRacer (the card) with {d['host_threads']} host threads {d['tc']:.2f} s "
            f"(**silicon**), host path included; medians of three. {d['ratio']:.1f} × ({d['rmin']:.1f}–{d['rmax']:.1f}, **derived**) compares the two rates; "
            f"the card ran the job once per pass, not {int(d['ratio'])} times. The index is already loaded on both sides: for one run from the files on, "
            f"Kraken 2 is faster. Classifications only: Kraken 2 also writes column 5; when the card does too, it is about {d['col5']:.1f} × (one pass). "
            "Progress within each run is drawn as linear; it was not measured.")


def readme(d):
    return f"""<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Written by make_race.py; do not edit. -->
# Race: Kraken 2 and ReadRacer in real time

![{alt(d)}](race.svg)

{caption(d)}

| File | What it is |
|---|---|
| `race.svg` | the animation for a README: no script, no external font, light and dark by the viewer's system setting; a still end state under `prefers-reduced-motion` |
| `race.gif` | the same frames in the light theme for places that take no SVG. A GIF cannot respect `prefers-reduced-motion` |
| `make_race.py` | writes `race.svg` and this page from the committed CSV files (standard library only); `--check` fails when they, or the GIF, no longer match the data |
| `render_gif.py` | makes `race.gif` from `race.svg` (needs Playwright with Chromium, and Pillow) |

## What the times are

- **Kraken 2, {d['tk']:.3f} s:** its own "processed in" time, the median of three runs. It starts after the index is loaded and includes reading and parsing the FASTQ,
  classifying, and formatting and writing the lines. With process start and index load the median is {d['cold']:.2f} s; that time is not used here.
- **The card, {d['tc']:.3f} s:** from opening the FASTQ to the last output line, the median of three passes: the same boundary. The index load, the programming
  and the start and exit of the host tool are outside.
- **Both:** reads in memory (`/dev/shm`), output to `/dev/null`.
- **The slowest of the three Kraken 2 runs** had another process beside it. With that run as fast as the fastest, the ratio would be {d['unbiased']:.1f} ×.

Sources: `evidence/gate2/t16/2026-12-23_cpu_baseline_paused/runs.csv` (`oracle_s`), `evidence/gate2/t14/2026-12-25_p6_main_1m/runs.csv` (`e2e_s`),
`evidence/gate3/figures/figures.csv` (rates and ratios). The script refuses to draw when the times and the published rates disagree.

## Alt text

{alt(d)}
"""


def gif_info(data):
    """(loop length in s, comment, loops for ever) of a GIF."""
    size = lambda flags: 3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0
    p, cs, comment, loops = 13 + size(data[10]), 0, b"", False
    while data[p] != 0x3B:
        if data[p] == 0x21:
            kind, p = data[p + 1], p + 2
            if kind == 0xF9:
                cs += int.from_bytes(data[p + 2:p + 4], "little")
        else:
            kind, p = 0x2C, p + 10 + size(data[p + 9]) + 1
        block = b""
        while data[p]:
            block += data[p + 1:p + 1 + data[p]]
            p += 1 + data[p]
        p += 1
        if kind == 0xFE:
            comment += block
        if kind == 0xFF and block == b"NETSCAPE2.0\x01\0\0":
            loops = True
    return cs / 100, comment.decode("ascii", "replace"), loops


def main():
    if sys.argv[1:] not in ([], ["--check"]):
        sys.exit(__doc__)
    d = load()
    out = {"race.svg": svg(d), "README.md": readme(d)}
    if not sys.argv[1:]:
        for name, s in out.items():
            (HERE / name).write_text(s, encoding="utf-8")
            print(f"wrote {name}, {len(s.encode())} bytes")
        return
    bad = []
    for name, s in out.items():
        p = HERE / name
        if not p.exists() or p.read_bytes() != s.encode():
            bad.append(f"{name} is not what the data gives; run make_race.py")
    try:
        secs, comment, loops = gif_info((HERE / "race.gif").read_bytes())
        if hashlib.sha256(out["race.svg"].encode()).hexdigest() not in comment:
            bad.append("race.gif was not made from this race.svg; run render_gif.py")
        if abs(secs - (PRE + d["tk"] + HOLD)) > 0.03 or not loops:
            bad.append(f"race.gif: loop of {secs} s, expected {PRE + d['tk'] + HOLD:.2f} s for ever")
    except (OSError, IndexError) as e:
        bad.append(f"race.gif cannot be read: {e!r}")
    for b in bad:
        print("MISMATCH:", b)
    if bad:
        sys.exit(1)
    print(f"RACE OK: Kraken 2 {d['tk']:.3f} s, card {d['tc']:.3f} s, {d['ratio']:.1f} x")


if __name__ == "__main__":
    main()
