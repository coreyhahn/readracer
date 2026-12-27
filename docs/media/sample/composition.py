#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""What lives in a sample, from its classification: read shares per major group and top genera. Standard library only.

  composition.py count LINES --taxdump ZIP --name NAME --title TEXT --source TEXT [--unit "read pairs"]
                              LINES: Kraken 2's output, or km_host's (the first three columns are read). Writes NAME.json here
                              ZIP: NCBI's taxonomy, taxdump_archive/taxdmp_<date>.zip
  composition.py names NAME --taxdump ZIP     reads parents, ranks and names again, for the counts in NAME.json
  composition.py draw NAME    writes NAME.svg and NAME.md from NAME.json
  composition.py --check      exit 1 if an SVG or a table here no longer matches its JSON

A share is a share of ALL reads, the unclassified ones included. It is a share of reads under one index, not an abundance: genomes differ in
size, the index knows some branches better than others, and a read can only be given to what the index holds."""
import argparse
import hashlib
import json
import sys
import zipfile
from collections import Counter
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
GENERA, PHYLA, SHOWN = 10, 6, 0.0005     # bars at most; a group below 0.05 % goes to "other"
CAVEAT = ("Read shares under this index, not abundances: larger genomes give more reads,",
          "and organisms that the index lacks end up unclassified or with a relative.")
NONE, HIGH = "Unclassified", "Classified, above phylum level"


def taxonomy(dump):
    """taxid -> (parent, rank code, name), from NCBI's taxonomy dump (a taxdmp zip file). The codes are Kraken 2's: R, P, C, O, F, G, S, and a
    number for the steps below the last of them."""
    codes, up, names = {"phylum": "P", "class": "C", "order": "O", "family": "F", "genus": "G", "species": "S"}, {}, {}
    with zipfile.ZipFile(dump) as z:
        with z.open("nodes.dmp") as f:
            for ln in f:
                x = ln.split(b"\t|\t", 3)
                up[int(x[0])] = (int(x[1]), x[2].decode())
        with z.open("names.dmp") as f:
            for ln in f:
                if ln.endswith(b"scientific name\t|\n"):
                    x = ln.split(b"\t|\t", 2)
                    names[int(x[0])] = x[1].decode()
    out = {}

    def get(t):
        if t not in out:
            parent, rank = up[t]
            if t == 1:
                code = "R"
            elif rank in codes:
                code = codes[rank]
            else:
                above = get(parent)[1]
                code = above[0] + str(int(above[1:] or 0) + 1)
            out[t] = (parent, code, names[t])
        return out[t]
    return get


def with_lineage(taxa, dump):
    """{taxid: reads} -> {taxid: [parent, rank code, name, reads]}, the lineage of every taxon included."""
    get, need = taxonomy(dump), {}
    for t in sorted(taxa):
        while t not in need:
            need[t] = get(t)
            t = need[t][0]
    return {str(t): [*need[t], taxa.get(t, 0)] for t in sorted(need)}


def write(doc):
    (HERE / f"{doc['name']}.json").write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).replace('],"', '],\n"') + "\n")


def count(lines, dump, name, title, source, unit):
    taxa, n, h = Counter(), 0, hashlib.sha256()
    with open(lines, "rb") as f:
        for ln in f:
            h.update(ln)
            c, _id, taxid, _rest = ln.split(b"\t", 3)
            if (c == b"C") != (taxid != b"0"):
                sys.exit(f"line {n + 1}: {c!r} with taxid {taxid!r}")
            taxa[taxid] += 1
            n += 1
    none = taxa.pop(b"0", 0)
    write({"name": name, "title": title, "source": source, "unit": unit, "total": n, "lines_sha256": h.hexdigest(), "unclassified": none,
           "taxa": with_lineage({int(t): v for t, v in taxa.items()}, dump)})


def names(name, dump):
    doc = json.loads((HERE / f"{name}.json").read_text())
    doc["taxa"] = with_lineage({int(t): v[3] for t, v in doc["taxa"].items() if v[3]}, dump)
    write(doc)


def lineage(taxa, t):
    out = []
    while True:
        parent, rank, name, _n = taxa[t]
        out.append((rank, name))
        if parent == int(t):
            return out
        t = str(parent)


def split(doc):
    """(groups, genera, reads placed above genus level): Counters over the whole sample."""
    groups, genera, above = Counter({NONE: doc["unclassified"]}), Counter(), 0
    for t, (*_x, n) in doc["taxa"].items():
        if not n:
            continue
        line = lineage(doc["taxa"], t)
        ranks, names = dict(reversed(line)), {name for _r, name in line}
        kingdom = next((k for k in ("Bacteria", "Archaea", "Viruses", "Eukaryota") if k in names), None)
        if "Homo sapiens" in names:
            groups["Human"] += n
        elif kingdom == "Bacteria" and "P" in ranks:
            groups[ranks["P"]] += n
        elif kingdom in ("Archaea", "Viruses"):
            groups[kingdom] += n
        elif kingdom == "Eukaryota":
            groups["Fungi" if "Fungi" in names else "Other eukaryotes"] += n
        else:
            groups[HIGH] += n
        if "G" in ranks:
            genera[ranks["G"]] += n
        else:
            above += n
    if sum(groups.values()) != doc["total"] or sum(genera.values()) + above + doc["unclassified"] != doc["total"]:
        sys.exit("the groups do not add up to the reads")
    return groups, genera, above


def rows(doc):
    """The bars: ([(name, reads, grey)] of the groups, the same of the genera)."""
    groups, genera, above = split(doc)
    named = [(k, v) for k, v in groups.most_common() if k not in (NONE, HIGH)]
    top = [x for x in named if x[1] >= SHOWN * doc["total"]][:PHYLA]
    rest = sum(v for _k, v in named) - sum(v for _k, v in top)
    a = [(k, v, False) for k, v in top] + [("Other groups", rest, True)] * bool(rest)
    a += [(HIGH, groups[HIGH], True)] * bool(groups[HIGH]) + [(NONE, groups[NONE], True)]
    best = [x for x in genera.most_common(GENERA) if x[1] >= SHOWN * doc["total"]]
    b = [(k, v, False) for k, v in best]
    rest = sum(genera.values()) - sum(v for _k, v in best)
    b += [(f"Other genera ({len(genera) - len(best)})", rest, True)] * bool(rest)
    b += [("Classified, above genus level", above, True)] * bool(above) + [(NONE, doc["unclassified"], True)]
    return a, b


def pct(v, total):
    x = 100 * v / total
    return f"{x:.1f} %" if x >= 0.1 or not v else f"{x:.2f} %" if x >= 0.01 else "< 0.01 %"


STYLE = """
  svg { color-scheme: light dark; --surface: #ffffff; --ink: #191919; --ink2: #595959; --grid: #e7e7e7; --axis: #c2c2c2;
        --bar: #257de0; --rest: #8a8a8a; }
  @media (prefers-color-scheme: dark) {
    svg { --surface: #191919; --ink: #efefef; --ink2: #b0b0b0; --grid: #303030; --axis: #5a5a5a; --bar: #338ced; --rest: #8f8f8f; }
  }
  text { font-family: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; font-size: 16px; fill: var(--ink); }
  .title { font-size: 22px; font-weight: 650; }
  .head { font-weight: 650; }
  .soft { fill: var(--ink2); }
  .note { font-size: 14.5px; fill: var(--ink2); }
  .halo { paint-order: stroke; stroke: var(--surface); stroke-width: 5px; stroke-linejoin: round; }
  .grid { stroke: var(--grid); }
  .axis { stroke: var(--axis); }
  .bar { fill: var(--bar); }
  .rest { fill: var(--rest); }
"""
W, X0, X1, ROW = 640, 250, 560, 27


def summary(doc):
    c = doc["total"] - doc["unclassified"]
    return f"{doc['total']:,} {doc['unit']}: {pct(c, doc['total'])} classified, {pct(doc['unclassified'], doc['total'])} unclassified"


def alt(doc):
    a, b = rows(doc)

    def say(r):
        return ", ".join(f"{k} {pct(v, doc['total'])}" for k, v, _g in r)
    return f"Two bar charts of read shares. {doc['title']}. {summary(doc)}. By group: {say(a)}. By genus: {say(b)}. {' '.join(CAVEAT)}"


def draw(doc):
    out, (a, b) = [], rows(doc)
    peak = max(v for _k, v, _g in a + b) / doc["total"]
    top = next(x for x in (0.1, 0.2, 0.4, 0.6, 0.8, 1.0) if x >= peak)
    step = {0.1: 2, 0.2: 5, 0.4: 10}.get(top, 20)

    def text(x, y, s, cls="", anchor="start"):
        out.append(f'<text x="{x:g}" y="{y:g}" class="{cls}" text-anchor="{anchor}">{escape(s)}</text>')

    def panel(y, head, items):
        text(24, y, head, "head")
        y += 14
        end = y + ROW * len(items)
        for p in range(0, round(100 * top) + 1, step):
            x = X0 + p / 100 / top * (X1 - X0)
            out.append(f'<path class="{"grid" if p else "axis"}" d="M{x:.2f} {y}V{end}"/>')
            text(round(x, 2), end + 18, f"{p} %" if p else "0", "soft", "middle")
        for i, (name, v, grey) in enumerate(items):
            yy, w = y + 4 + ROW * i, v / doc["total"] / top * (X1 - X0)
            r = min(4, w / 2)
            text(X0 - 10, yy + 15, name, "soft" if grey else "", "end")
            out.append(f'<path class="{"rest" if grey else "bar"}" d="M{X0} {yy}h{w - r:.2f}q{r:.2f} 0 {r:.2f} {r:.2f}v{19 - 2 * r:.2f}'
                       f'q0 {r:.2f} {-r:.2f} {r:.2f}H{X0}z"><title>{escape(name)}: {v:,} {escape(doc["unit"])}, {pct(v, doc["total"])}</title></path>')
            text(X0 + round(w, 2) + 8, yy + 15, pct(v, doc["total"]), "halo")
        return end + 18

    text(24, 40, doc["title"], "title")
    text(24, 66, summary(doc), "soft")
    y = panel(104, f"By group, share of all {doc['unit']}", a)
    y = panel(y + 40, f"By genus, share of all {doc['unit']}", b)
    y += 34
    for s in (*CAVEAT, *doc["source"].split("\n")):
        text(24, y, s, "note")
        y += 20
    h = y - 4
    body = "\n".join(out)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {h}" width="{W}" height="{h}" role="img" aria-labelledby="t d">\n'
            f'<!-- SPDX-License-Identifier: Apache-2.0. Written by composition.py; do not edit. -->\n<title id="t">{escape(doc["title"])}</title>\n'
            f'<desc id="d">{escape(alt(doc))}</desc>\n<style>{STYLE}</style>\n'
            f'<rect x="0.5" y="0.5" width="{W - 1}" height="{h - 1}" rx="8" fill="var(--surface)" class="axis"/>\n{body}\n</svg>\n')


def table(doc):
    def part(head, items):
        return [f"| {head} | {doc['unit']} | share |", "|---|---:|---:|", *(f"| {k} | {v:,} | {pct(v, doc['total'])} |" for k, v, _g in items), ""]
    a, b = rows(doc)
    return "\n".join([
        "<!-- SPDX-License-Identifier: Apache-2.0 -->", "<!-- Written by composition.py; do not edit. -->", f"# {doc['title']}", "",
        f"![{alt(doc)}]({doc['name']}.svg)", "", f"{summary(doc)}. {' '.join(CAVEAT)}", "", *part("Group", a), *part("Genus", b),
        *doc["source"].split("\n"), "", f"Classification output: sha256 `{doc['lines_sha256']}`.", ""])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    sub = ap.add_subparsers(dest="what")
    c = sub.add_parser("count")
    c.add_argument("lines")
    for o in ("--taxdump", "--name", "--title", "--source"):
        c.add_argument(o, required=True)
    c.add_argument("--unit", default="read pairs")
    m = sub.add_parser("names")
    m.add_argument("name")
    m.add_argument("--taxdump", required=True)
    sub.add_parser("draw").add_argument("name")
    a = ap.parse_args()
    if a.what == "count":
        count(a.lines, a.taxdump, a.name, a.title, a.source.replace("\\n", "\n"), a.unit)
        return
    if a.what == "names":
        names(a.name, a.taxdump)
        return
    if a.what != "draw" and not a.check:
        ap.error("count, names, draw or --check")
    for p in sorted(HERE.glob("*.json")) if a.check else [HERE / f"{a.name}.json"]:
        doc = json.loads(p.read_text())
        for f, text in ((p.with_suffix(".svg"), draw(doc)), (p.with_suffix(".md"), table(doc))):
            if not a.check:
                f.write_text(text)
            elif not f.is_file() or f.read_text() != text:
                sys.exit(f"CHECK FAILED: {f.name} is not what {p.name} gives")
    if a.check:
        print("COMPOSITION OK")


if __name__ == "__main__":
    main()
