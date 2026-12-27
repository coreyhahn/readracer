# SPDX-License-Identifier: Apache-2.0
"""Input and verdict of tb_net_batch (kmer Gate 2 Task 12b). Expected values come from the vector sets (the model's records), never from RTL.

  prep  --set DIR [--db NAME] --out DIR [--first N] [--batch N] [--trace 0|1|both] [--k2d DIR] [--parents all|needed]
        DIR is a flattened set (ref/tbprep.py: tb/gen/<set>). --k2d serves the whole hash.k2d of that database directory
        instead of the set's sparse images. --batch: fragments per batch (default all). trace both: every batch twice.
  judge --dir DIR (prep's) --run DIR (the simulation's) [--card calls.bin counters.json]     exit 0 only if everything agrees
"""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CORE = HERE.parent.parent
sys.path.insert(0, str(CORE / "ref"))
CSRS = {"C": (0x110, 1), "VMASK": (0x114, 1), "M": (0x118, 2), "MAH": (0x120, 2), "L1": (0x128, 1), "L2": (0x12C, 1), "L3": (0x130, 1),
        "S0": (0x140, 1), "S1": (0x144, 1), "S2": (0x148, 1), "S3": (0x14C, 1), "NODE_COUNT": (0x10C, 1)}
CNT = {"ENG_CYC": 0x300, "FRAGS_IN": 0x308, "CALLS_OUT": 0x30C, "BASES": 0x310, "IN_STARVE": 0x318, "OUT_STALL": 0x320, "OVERRUN": 0x328,
       "MALFORMED": 0x32C, "OVERSIZE": 0x330}


def cases_of(d: Path, db: str | None):
    out = []
    for ln in (d / "cases.txt").read_text().splitlines():
        t = ln.split()
        nt = int(t[6])
        nl = int(t[7 + nt])
        lk = [tuple(map(int, t[8 + nt + 3 * j:11 + nt + 3 * j])) for j in range(nl)]
        out.append({"id": t[0], "db": t[1], "frag": bytes.fromhex(t[4]), "call": bytes.fromhex(t[5]),
                    "trace": [bytes.fromhex(x) for x in t[7:7 + nt]], "lookups": lk})
    dbs = sorted({c["db"] for c in out})
    db = db or dbs[0]
    return db, [c for c in out if c["db"] == db]


def prep(a):
    d, out = Path(a.set), Path(a.out)
    db, cs = cases_of(d, a.db)
    cs = cs[:a.first] if a.first else cs
    out.mkdir(parents=True, exist_ok=True)
    csr = {k: int(v, 16) for k, v in (ln.split() for ln in (d / db / "csr.txt").read_text().splitlines())}
    regs = []
    parent = dict(tuple(int(x, 16) for x in ln.split()) for ln in (d / db / "parent.txt").read_text().splitlines())
    if a.k2d:
        from kmer.k2db import HASH_HEADER_SIZE, K2Db
        k = K2Db(str(a.k2d))
        assert k.capacity == csr["C"], (k.capacity, csr["C"])
        full = dict(enumerate(k.taxonomy.parent.tolist()))
        assert all(full[i] == p for i, p in parent.items())
        if a.parents == "all":
            parent = full
        (out / "table.txt").write_text(f"k2d {Path(a.k2d).resolve()}/hash.k2d {HASH_HEADER_SIZE} {csr['C']} 0 {csr['L1']} {csr['L2']} {csr['L3']}\n")
    else:
        (out / "table.txt").write_text("img " + " ".join(str((d / db / f"img_c{c}.txt").resolve()) for c in range(4)) + "\n")
    for n, (addr, w) in CSRS.items():
        for i in range(w):
            regs.append((addr + 4 * i, csr[n] >> (32 * i) & 0xFFFFFFFF))
    for c in range(4):                                          # BASE_c: the card's addresses, channel c at c x 16 GiB / 4
        regs += [(0x150 + 8 * c, 0), (0x154 + 8 * c, c)]
    regs.append((0x108, 2))
    nxt = None
    for i in sorted(parent):
        if i != nxt:
            regs.append((0x180, i))
        regs.append((0x184, parent[i]))
        nxt = i + 1
    (out / "regs.txt").write_text("".join(f"{x:04x} {v:08x}\n" for x, v in regs))
    n = a.batch or len(cs)
    traces = [0, 1] if a.trace == "both" else [int(a.trace)]
    beats, batches, exp = [], [], []
    for at in range(0, len(cs), n):
        for tr in traces:
            b = cs[at:at + n]
            data = b"".join(c["frag"] for c in b)
            last = len(data) % 32 or 32
            data += bytes(-len(data) % 32)
            beats += [f"{int.from_bytes(data[i:i + 32], 'little'):064x}\n" for i in range(0, len(data), 32)]
            batches.append(f"{len(b)} {tr} {len(data) // 32} {(1 << last) - 1:08x}\n")
            exp.append({"first": at, "n": len(b), "trace": tr})
    (out / "beats.hex").write_text("".join(beats))
    (out / "batches.txt").write_text("".join(batches))
    (out / "expect.json").write_text(json.dumps({"set": str(d.resolve()), "db": db, "first": a.first, "batches": exp}))
    print(f"PREP {d.name}/{db}: {len(cs)} fragments, {len(batches)} batches, {len(beats)} beats, {len(parent)} parents")


def expected(cs, trace):
    words, look, lines, slices = [], [0] * 4, [0] * 4, []
    for i, c in enumerate(cs):
        at = len(words)
        if trace:
            words += c["trace"]
        call = i.to_bytes(4, "little") + c["call"][4:]
        words += [call[:8], call[8:]]
        slices.append((at, len(words)))
        for ch, home, cells in c["lookups"]:
            look[ch] += 1
            lines[ch] += (home + cells - 1) // 16 - home // 16 + 1
    return words, look, lines, slices


def read_run(run: Path):
    recs, cur = [], []
    for ln in (run / "records.txt").read_text().split():
        if ln == "LAST":
            recs.append(cur)
            cur = []
        else:
            cur.append(bytes.fromhex(ln)[::-1] if set(ln) <= set("0123456789abcdef") else ln.encode())
    cnt = []
    for ln in (run / "counters.txt").read_text().splitlines():
        w = ln.split()[2:]
        v = [int(x, 16) if set(x) <= set("0123456789abcdef") else -1 for x in w]
        at = lambda off: v[(off - 0x300) // 4]                                                     # noqa: E731
        r = {k: at(o) for k, o in CNT.items()}
        r["LOOKUPS"] = [at(0x340 + 8 * c) for c in range(4)]
        r["LINES"] = [at(0x360 + 8 * c) for c in range(4)]
        r["PROBE_OVR"] = [at(0x380 + 4 * c) for c in range(4)]
        r["PROBE_HWM"] = [at(0x390 + 4 * c) for c in range(4)]
        r["AR_STALL"] = [at(0x3A0 + 8 * c) for c in range(4)]
        r["INFLIGHT"] = [at(0x3C0 + 8 * c) for c in range(4)]
        r["STATUS"] = v[56]
        cnt.append(r)
    return recs, cnt


def calls_of(words, n):
    """The CALL records of a TRACE batch: after every END record (kind 3 in the top byte) come the two words of a CALL."""
    out, i = [], 0
    while i < len(words) and len(out) < n:
        if words[i][7] == 3:
            out.append(b"".join(words[i + 1:i + 3]))
            i += 3
        else:
            i += 1
    return out


def judge(a):
    d, run = Path(a.dir), Path(a.run)
    e = json.loads((d / "expect.json").read_text())
    _, cs = cases_of(Path(e["set"]), e["db"])
    recs, cnt = read_run(run)
    bad = 0
    if len(recs) != len(e["batches"]) or len(cnt) != len(recs):
        print(f"JUDGE {len(recs)} batches with a tlast, {len(cnt)} counter rows, expected {len(e['batches'])}")
        bad += 1
    nf = nl = 0
    for k, (b, got, c) in enumerate(zip(e["batches"], recs, cnt)):
        frs = cs[b["first"]:b["first"] + b["n"]]
        want, look, lines, sl = expected(frs, b["trace"])
        nf += b["n"]
        nl += sum(look)
        wrong_calls = None
        if b["trace"]:
            g = calls_of(got, b["n"])
            w = [i.to_bytes(4, "little") + f["call"][4:] for i, f in enumerate(frs)]
            wrong_calls = sum(1 for i in range(b["n"]) if i >= len(g) or g[i] != w[i])
        elif got != want:
            wrong_calls = sum(1 for (x, y) in sl if got[x:y] != want[x:y])
        ok = got == want and c["LOOKUPS"] == look and c["LINES"] == lines and c["FRAGS_IN"] == c["CALLS_OUT"] == b["n"]
        if not ok:
            bad += 1
            if bad <= 5:
                print(f"BATCH {k} (first {b['first']}, {b['n']} fragments, trace {b['trace']}) WRONG: {len(got)} words, want {len(want)}; {wrong_calls} wrong CALLs; "
                      f"LOOKUPS {c['LOOKUPS']} want {look}; LINES {c['LINES']} want {lines}; STATUS {c['STATUS']:#x}")
                for i, (x, y) in enumerate(zip(got, want)):
                    if x != y:
                        fr = next(j for j, (p, q) in enumerate(sl) if p <= i < q)
                        print(f"   first wrong word {i}: fragment {fr} ({frs[fr]['id']}): got {x[::-1].hex()} want {y[::-1].hex()}")
                        break
    print(f"JUDGE {'OK' if not bad else 'WRONG'} {Path(e['set']).name}/{e['db']}: {len(recs)} batches, {nf} fragments, {nl} lookups expected, {bad} batches wrong; "
          f"ENG_CYC {[c['ENG_CYC'] for c in cnt][:6]}")
    if a.card:
        card = Path(a.card[0]).read_bytes()
        cc = json.loads(Path(a.card[1]).read_text())["counters"]
        g = calls_of(recs[0], e["batches"][0]["n"])
        card = [card[i:i + 16] for i in range(0, len(card), 16)]
        w = [i.to_bytes(4, "little") + f["call"][4:] for i, f in enumerate(cs[:len(card)])]
        same = sum(x == y for x, y in zip(g, card))
        print(f"CARD: {same} of {len(card)} CALLs equal to this run's; right CALLs: card {sum(x == y for x, y in zip(card, w))}, this run {sum(x == y for x, y in zip(g, w))}")
        # Most wrong CALLs are the same empty record (hash groups 0, k-mer count as it should be, unclassified): equal by default, no evidence.
        # What says something: the fragments whose CALL is not "taxon 0, no hit group", their number on either side, in both, and equal in both.
        def body(r): return r[4:]                                                                        # noqa: E704
        def some(r): return r[4:8] != bytes(4) or r[11:14] != bytes(3)                                   # noqa: E704
        x, y = [some(r) for r in g], [some(r) for r in card]
        both = [i for i in range(len(card)) if x[i] and y[i]]
        eq = sum(body(g[i]) == body(card[i]) for i in both)
        n = len(card)
        by_shift = [sum(x[i] and y[(i + s) % n] and body(g[i]) == body(card[(i + s) % n]) for i in range(n)) for s in range(1, n)]
        print(f"CARD: CALLs with a taxon or a hit group: card {sum(y)}, this run {sum(x)}, in both {len(both)}, equal in both {eq} "
              f"(chance: {sum(by_shift) / len(by_shift):.2f} on average, {max(by_shift)} at most, over all shifts of the fragment order)")
        for f in ("LOOKUPS", "LINES", "PROBE_HWM", "ENG_CYC", "AR_STALL", "INFLIGHT"):
            print(f"CARD {f}: card {cc[f]} this run {cnt[0][f]}")
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="c", required=True)
    p = sub.add_parser("prep")
    p.add_argument("--set", required=True), p.add_argument("--db"), p.add_argument("--out", required=True)
    p.add_argument("--first", type=int, default=0), p.add_argument("--batch", type=int, default=0)
    p.add_argument("--trace", default="1"), p.add_argument("--k2d"), p.add_argument("--parents", default="needed")
    j = sub.add_parser("judge")
    j.add_argument("--dir", required=True), j.add_argument("--run", required=True), j.add_argument("--card", nargs=2)
    a = ap.parse_args()
    return prep(a) or 0 if a.c == "prep" else judge(a)


if __name__ == "__main__":
    sys.exit(main())
