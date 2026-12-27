# SPDX-License-Identifier: Apache-2.0
"""Inputs and expected results of tb_km_unpack (kmer Gate 1 Task 6; ledger ruling P-2; docs/rtl.md §2.5, §6.5).

    kmpy ref/gen_unpack_tests.py <vectors_dir> <out_dir>      (make -C tb gen_unpack: tb/vectors -> tb/gen/unpack)

The batches the testbench streams into km_unpack -> km_dispatch -> km_lbuf[16], and per fragment the descriptor and
the symbol stream each lane must deliver:

  * every committed case of the five sets (tb/vectors/<set>/cases.json, frag_hex concatenated in the set's order),
    one batch per set and per beat alignment: alignment a puts a fillers (n = 0 fragments) in front, so every case
    is seen starting at each of the four 8-byte words of a 256-bit beat;
  * directed batches (Review Focus 2 and docs/rtl.md §2.5 / §6.5): 4 headers in one beat, n = 0, the lone 5, odd n,
    fragments ending on a beat's last byte, n = 16,368 and 16,369 (and 16,376, 100,000), reserved header bits
    (with n small, n = 0 and n > FRAG_MAX_SYM), symbols 6 and 15 (in the header word, mid, last, deep in a long
    fragment), two and three 5s, a MALFORMED fragment between two good ones, empty mates, nonzero padding, enough
    maximal fragments to fill all 16 lane buffers, tlast early, tlast late (drain; the next GO during the drain),
    N_FRAGS = 0.

The expected descriptor is the card's rule (arch.md §10.1 note of 2026-12-16, docs/rtl.md §6.5): header bits [31:24]
nonzero -> MALFORMED; else n > 16,368 -> OVERSIZE (symbols not examined); else a symbol 6-15 or a second 5 ->
MALFORMED; else PAIRED iff one 5. Padding is not examined by the card (framing by n, ruling K-11). For the committed
cases the symbol stream comes from vecfmt.parse_fragment (the reference parse; its mates as ACGTN map back to the
symbols 0-4, joined by one 5 when paired), and the card rule is checked against it; for every directed fragment the
card rule is cross-checked with parse_fragment (it must raise for every MALFORMED fragment and for nonzero padding,
and agree on the symbols of every other fragment it accepts).

Written to <out_dir> (each file's first line is its row count; written atomically, tmp + rename):
  beats.txt    tdata_hex(64 digits, byte 0 = bits [7:0]) tlast
  batches.txt  name n_frags beat_end framing_err go_early go_mid align kind hold_lanes hold_ord
               beat_end = beats consumed from the start of the run when this batch (and any drain) is over;
               go_early 1 (a late-tlast batch): the testbench issues the next GO as soon as busy falls, while
               the drain runs, and checks this batch together with the next one; go_mid 1: one extra GO pulse during the batch (must be ignored); kind 0 committed set, 1
               directed; hold_lanes / hold_ord: cycles after GO during which every lane's ready / the order
               FIFO's ready is held 0 (to fill the descriptor FIFOs and the order FIFO).
  frags.txt    batch cls n malformed oversize paired len hash id
               cls 0 committed case, 1 directed, 2 alignment filler; len = symbols the lane delivers (5 included,
               0 for a fragment with nothing to scan); hash = FNV-1a 64 over those symbols (one byte each), hex.
  MANIFEST.sha256  over the three files.
"""
from __future__ import annotations

import json
import os
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I does not add the script's directory

from kmer import vecfmt  # noqa: E402

FRAG_MAX_SYM = 16368          # km_pkg::FRAG_MAX_SYM (ruling G1-2)
SETS = ("synth", "edge", "layout", "paired", "real")
ALIGNS = 4
CODE = {c: i for i, c in enumerate(vecfmt.LETTER)}   # ACGTN -> 0..4


def fnv(syms) -> int:
    h = 0xCBF29CE484222325
    for s in syms:
        h = ((h ^ s) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def pack(syms, n=None, res=0, pad=None) -> bytes:
    """A fragment from raw nibbles (any 0-15), header n (default len(syms)) and reserved byte res. pad: bytes
    written over the padding (nibble-level: a list of (nibble_index, value) with nibble index counted from the
    first symbol)."""
    n = len(syms) if n is None else n
    nib = list(syms)
    total = (8 + n + 15) // 16 * 16 - 8           # symbol nibbles incl. padding
    nib += [0] * (total - len(nib))
    for i, v in pad or ():
        nib[i] = v
    body = bytes(nib[2 * i] | (nib[2 * i + 1] << 4) for i in range(total // 2))
    return (n | (res << 24)).to_bytes(4, "little") + body


def card_expect(frag: bytes):
    """(n, malformed, oversize, paired, symbols delivered) by the card's rule."""
    word = int.from_bytes(frag[:4], "little")
    n, res = word & 0xFFFFFF, word >> 24
    if len(frag) != (8 + n + 15) // 16 * 8:
        raise ValueError("fragment length does not match its header")
    if res:
        return n, 1, 0, 0, []
    if n > FRAG_MAX_SYM:
        return n, 0, 1, 0, []
    syms = [(frag[4 + j // 2] >> (4 * (j & 1))) & 15 for j in range(n)]
    if any(s > 5 for s in syms) or syms.count(5) > 1:
        return n, 1, 0, 0, []
    return n, 0, 0, int(syms.count(5) == 1), syms


def model_syms(frag_hex: str):
    """The reference parse (vecfmt.parse_fragment) as the symbol stream a lane delivers."""
    mates = vecfmt.parse_fragment(frag_hex)
    out = [CODE[c] for c in mates[0]]
    if len(mates) == 2:
        out += [5] + [CODE[c] for c in mates[1]]
    return out, len(mates) == 2


class Run:
    def __init__(self):
        self.beats: list[tuple[int, int]] = []
        self.batches: list[str] = []
        self.frags: list[str] = []
        self.n_cases = 0
        self.n_directed = 0

    def batch(self, name, frags, *, kind, align=0, early=None, late_junk=None, go_early=0, go_mid=0, rng=None,
              hold_lanes=0, hold_ord=0):
        """frags: list of (cls, id, bytes, expected tuple). early: beat index (within the batch) that gets an extra
        tlast. late_junk: number of junk beats after the end beat (the end beat then has no tlast; the last junk
        beat has)."""
        stream = b"".join(f[2] for f in frags)
        stream += b"\x00" * (-len(stream) % 32)
        beats = [[int.from_bytes(stream[i:i + 32], "little"), 0] for i in range(0, len(stream), 32)]
        fe = 0
        if beats:
            beats[-1][1] = 1
        if early is not None:
            assert 0 <= early < len(beats) - 1
            beats[early][1] = 1
            fe = 1
        if late_junk:
            beats[-1][1] = 0
            for j in range(late_junk):
                # odd junk beats look like fragments (four 8-byte ones, n 0-8): a drain that parsed them would
                # frame them, not skip them
                if j % 2:
                    junk = b"".join(pack(rnd_syms(rng, rng.randrange(0, 9))) for _ in range(4))
                    beats.append([int.from_bytes(junk, "little"), int(j == late_junk - 1)])
                else:
                    beats.append([rng.getrandbits(256), int(j == late_junk - 1)])
            fe = 1
        bi = len(self.batches)
        self.beats += [tuple(b) for b in beats]
        self.batches.append(f"{name} {len(frags)} {len(self.beats)} {fe} {go_early} {go_mid} {align} {kind} "
                            f"{hold_lanes} {hold_ord}")
        for cls, fid, _b, (n, mal, ovs, pr, syms) in frags:
            self.frags.append(f"{bi} {cls} {n} {mal} {ovs} {pr} {len(syms)} {fnv(syms):016x} {fid}")
            self.n_cases += cls == 0
            self.n_directed += cls == 1


def directed_frag(fid, frag, cls=1):
    exp = card_expect(frag)
    n, mal, ovs, pr, syms = exp
    try:
        msyms, mpaired = model_syms(frag.hex())
        accepted = True
    except ValueError:
        accepted = False
    if mal:
        if accepted:
            raise AssertionError(f"{fid}: card says MALFORMED, parse_fragment accepts it")
    elif fid.startswith("pad_"):
        if accepted:
            raise AssertionError(f"{fid}: parse_fragment accepts nonzero padding")
    elif accepted:
        if not ovs and (msyms != syms or mpaired != bool(pr)):
            raise AssertionError(f"{fid}: card rule and parse_fragment disagree")
    elif not ovs:
        raise AssertionError(f"{fid}: parse_fragment refuses a fragment the card accepts")
    return (cls, fid, frag, exp)


def rnd_syms(rng, n, paired=False):
    s = [rng.randrange(5) for _ in range(n)]
    if paired and n:
        s[rng.randrange(n)] = 5
    return s


def build(vec: Path) -> Run:
    rng = random.Random(20261216)
    run = Run()
    filler = lambda i: directed_frag(f"fill{i}", pack([]), cls=2)   # noqa: E731

    # ---- committed cases, four alignments per set
    for s in SETS:
        cases = json.loads((vec / s / "cases.json").read_text())["cases"]
        frags = []
        for c in cases:
            fh = c["fragment_hex"]
            syms, paired = model_syms(fh)
            exp = card_expect(bytes.fromhex(fh))
            if exp != (len(syms), 0, 0, int(paired), syms) or paired != bool(c["paired"]):
                raise AssertionError(f"{s}/{c['id']}: card rule and parse_fragment disagree")
            frags.append((0, f"{s}/{c['id']}", bytes.fromhex(fh), exp))
        for a in range(ALIGNS):
            run.batch(f"{s}_a{a}", [filler(i) for i in range(a)] + frags, kind=0, align=a)

    # ---- directed batch 1: framing corners
    d = []

    def align_beat():
        ln = sum(len(f[2]) for f in d)
        d.extend(filler(i) for i in range((-ln % 32) // 8))

    d.append(directed_frag("good_first", pack(rnd_syms(rng, 37))))
    align_beat()
    d += [directed_frag("hdr4_n0", pack([])), directed_frag("hdr4_n1", pack([2])),
          directed_frag("hdr4_n7", pack(rnd_syms(rng, 7))), directed_frag("hdr4_n8", pack(rnd_syms(rng, 8)))]
    d.append(directed_frag("n0", pack([])))
    d.append(directed_frag("lone5", pack([5])))
    for n in (1, 3, 9, 17, 33, 63, 101):
        d.append(directed_frag(f"odd_n{n}", pack(rnd_syms(rng, n))))
    align_beat()
    d.append(directed_frag("end_beat_n56", pack(rnd_syms(rng, 56))))       # 32 B: ends on the beat's last byte
    d.append(directed_frag("end_beat_n120", pack(rnd_syms(rng, 120))))     # 64 B
    d.append(directed_frag("w0_n8", pack(rnd_syms(rng, 8))))
    d.append(directed_frag("w1_to_w3_n104", pack(rnd_syms(rng, 104))))    # 56 B from word 1: ends on word 3
    d.append(directed_frag("res_bit24", pack(rnd_syms(rng, 10), res=0x01)))
    d.append(directed_frag("res_bit31", pack(rnd_syms(rng, 10), res=0x80)))
    d.append(directed_frag("res_n0", pack([], res=0xFF)))
    d.append(directed_frag("res_n20000", pack(rnd_syms(rng, 20000), res=0x10)))   # MALFORMED, not OVERSIZE
    d.append(directed_frag("after_res_big", pack(rnd_syms(rng, 25))))
    s = rnd_syms(rng, 12); s[0] = 6
    d.append(directed_frag("sym6_first", pack(s)))
    s = rnd_syms(rng, 12); s[-1] = 15
    d.append(directed_frag("sym15_last", pack(s)))
    s = rnd_syms(rng, 40); s[23] = 6
    d.append(directed_frag("sym6_mid", pack(s)))
    s = rnd_syms(rng, 300); s[250] = 15
    d.append(directed_frag("sym15_deep_n300", pack(s)))                    # multi-word MALFORMED: rolled back
    s = rnd_syms(rng, 5); s[4] = 9
    d.append(directed_frag("sym9_hdrword", pack(s)))
    d.append(directed_frag("good_after_mal", pack(rnd_syms(rng, 200, paired=True))))
    s = rnd_syms(rng, 20); s[3] = 5; s[15] = 5
    d.append(directed_frag("two5", pack(s)))
    d.append(directed_frag("55", pack([5, 5])))
    s = rnd_syms(rng, 90); s[1] = s[40] = s[89] = 5
    d.append(directed_frag("three5", pack(s)))
    s = rnd_syms(rng, 170); s[20] = 5; s[150] = 5
    d.append(directed_frag("two5_far", pack(s)))                           # second 5 in a later word
    # one 5 and MALFORMED: never PAIRED (arch.md §10.2; the flags pass to the CALL unchanged)
    s = rnd_syms(rng, 50); s[10] = 5; s[30] = 6
    d.append(directed_frag("one5_then_sym6", pack(s)))
    s = rnd_syms(rng, 50); s[10] = 15; s[30] = 5
    d.append(directed_frag("sym15_then_one5", pack(s)))
    s = rnd_syms(rng, 7); s[3] = 5; s[6] = 8
    d.append(directed_frag("one5_sym8_hdrword", pack(s)))
    s = rnd_syms(rng, 30); s[12] = 5
    d.append(directed_frag("one5_res", pack(s, res=0x08)))
    d.append(directed_frag("mal_mid_good1", pack(rnd_syms(rng, 60))))
    s = rnd_syms(rng, 60); s[30] = 7
    d.append(directed_frag("mal_mid", pack(s)))
    d.append(directed_frag("mal_mid_good2", pack(rnd_syms(rng, 60))))
    d.append(directed_frag("pair_empty_mate1", pack([5] + rnd_syms(rng, 40))))
    d.append(directed_frag("pair_empty_mate2", pack(rnd_syms(rng, 40) + [5])))
    d.append(directed_frag("pair_150_150", pack(rnd_syms(rng, 150) + [5] + rnd_syms(rng, 150))))
    d.append(directed_frag("pad_nonzero_n3", pack(rnd_syms(rng, 3), pad=[(3, 15), (4, 6), (7, 5)])))
    d.append(directed_frag("pad_nonzero_n16", pack(rnd_syms(rng, 16), pad=[(16, 5), (23, 15)])))
    for i in range(24):
        d.append(directed_frag(f"rnd{i}", pack(rnd_syms(rng, rng.randrange(1, 400), paired=rng.random() < 0.5))))
    run.batch("dir_framing", d, kind=1, go_mid=1)

    # ---- directed batch 2: the card limit
    d = []
    d.append(directed_frag("n16368", pack(rnd_syms(rng, FRAG_MAX_SYM))))
    d.append(directed_frag("n16368_paired", pack(rnd_syms(rng, FRAG_MAX_SYM, paired=True))))
    d.append(directed_frag("n16369", pack(rnd_syms(rng, FRAG_MAX_SYM + 1))))
    s = rnd_syms(rng, FRAG_MAX_SYM + 1); s[5] = 6; s[7] = s[9] = 5
    d.append(directed_frag("n16369_badsyms", pack(s)))                     # OVERSIZE: symbols not examined
    s = rnd_syms(rng, FRAG_MAX_SYM + 1); s[100] = 5
    d.append(directed_frag("n16369_one5", pack(s)))                        # OVERSIZE: not PAIRED
    d.append(directed_frag("n16376", pack(rnd_syms(rng, 16376))))
    d.append(directed_frag("n100000", pack(rnd_syms(rng, 100000))))
    d.append(directed_frag("res_n16369", pack(rnd_syms(rng, FRAG_MAX_SYM + 1), res=0x02)))
    s = rnd_syms(rng, FRAG_MAX_SYM); s[-1] = 6
    d.append(directed_frag("n16368_sym6_last", pack(s)))                   # maximal MALFORMED, rolled back
    d.append(directed_frag("small_after_max", pack(rnd_syms(rng, 30))))
    d.append(directed_frag("n16368_b", pack(rnd_syms(rng, FRAG_MAX_SYM, paired=True))))
    run.batch("dir_limit", d, kind=1)

    # ---- directed batch 3: fill every lane buffer (lanes held for 4,000 cycles, then the testbench's random stalls)
    d = []
    for i in range(80):
        d.append(directed_frag(f"big{i}", pack(rnd_syms(rng, rng.randrange(12000, FRAG_MAX_SYM + 1),
                                                         paired=rng.random() < 0.5))))
        for j in range(rng.randrange(3)):
            d.append(directed_frag(f"big{i}_s{j}", pack(rnd_syms(rng, rng.randrange(0, 60)))))
    run.batch("dir_fill", d, kind=1, hold_lanes=4000)

    # ---- directed batch 3b: many tiny fragments with the lanes and then the order FIFO held: every lane's descriptor
    # FIFO fills (dispatch waits for a descriptor slot), then the order FIFO (ORDER_DEPTH 1024) fills
    d = []
    for i in range(1100):
        r = rng.random()
        if r < 0.05:
            d.append(directed_frag(f"tiny{i}_res", pack(rnd_syms(rng, rng.randrange(0, 9)), res=0x40)))
        elif r < 0.10:
            s = rnd_syms(rng, rng.randrange(1, 9)); s[0] = 14
            d.append(directed_frag(f"tiny{i}_sym14", pack(s)))
        else:
            d.append(directed_frag(f"tiny{i}", pack(rnd_syms(rng, rng.randrange(0, 9), paired=rng.random() < 0.3))))
    run.batch("dir_many_small", d, kind=1, hold_lanes=3000, hold_ord=8000)

    # ---- directed batch 4: tlast early (and on the true end)
    d = [directed_frag(f"early{i}", pack(rnd_syms(rng, rng.randrange(0, 120), paired=rng.random() < 0.3)))
         for i in range(30)]
    nb = (sum(len(f[2]) for f in d) + 31) // 32
    run.batch("dir_tlast_early", d, kind=1, early=nb // 2)

    # ---- directed batch 5: tlast late (end beat without tlast, 7 junk beats, junk with tlast); the testbench issues the
    # next GO as soon as busy falls, while this drain runs
    d = [directed_frag(f"late{i}", pack(rnd_syms(rng, rng.randrange(0, 120), paired=rng.random() < 0.3)))
         for i in range(20)]
    run.batch("dir_tlast_late", d, kind=1, late_junk=8, go_early=1, rng=rng)

    # ---- directed batch 6: a clean batch right after the drain
    d = [directed_frag(f"post_late{i}", pack(rnd_syms(rng, rng.randrange(0, 80)))) for i in range(10)]
    run.batch("dir_after_late", d, kind=1)

    # ---- directed batch 7: N_FRAGS = 0
    run.batch("dir_empty", [], kind=1)

    # ---- directed batch 8: tlast late, the end fragment ending mid-beat, two junk beats; next GO during the drain
    d = [directed_frag("late2_a", pack(rnd_syms(rng, 70))), directed_frag("late2_b", pack(rnd_syms(rng, 9)))]
    run.batch("dir_tlast_late2", d, kind=1, late_junk=2, go_early=1, rng=rng)

    # ---- directed batch 9: a last clean batch
    d = [directed_frag(f"final{i}", pack(rnd_syms(rng, rng.randrange(0, 300), paired=True))) for i in range(12)]
    run.batch("dir_final", d, kind=1)
    return run


def write(run: Run, out: Path) -> dict[str, bytes]:
    files = {
        "beats.txt": f"{len(run.beats)}\n" + "".join(f"{d:064x} {t}\n" for d, t in run.beats),
        "batches.txt": f"{len(run.batches)}\n" + "".join(b + "\n" for b in run.batches),
        "frags.txt": f"{len(run.frags)}\n" + "".join(f + "\n" for f in run.frags),
    }
    files = {k: v.encode() for k, v in files.items()}
    files["MANIFEST.sha256"] = vecfmt.manifest_text(files).encode()
    out.mkdir(parents=True, exist_ok=True)
    for k, v in files.items():
        tmp = out / f".{k}.tmp"
        tmp.write_bytes(v)
        os.replace(tmp, out / k)
    return files


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    run = build(Path(sys.argv[1]))
    write(run, Path(sys.argv[2]))
    print(f"GEN_UNPACK {run.n_cases // ALIGNS} cases x{ALIGNS} alignments {run.n_directed} directed "
          f"{len(run.frags)} fragments {len(run.batches)} batches {len(run.beats)} beats")
    return 0


if __name__ == "__main__":
    sys.exit(main())
