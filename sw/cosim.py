# SPDX-License-Identifier: Apache-2.0
"""The parts of the co-simulation that need the model (Gate 2 Task 11). Called by sw/cosim.sh, which runs the simulator
and km_host between them.

  extid    --db DIR --out F                         the external ids for km_host
  batches  --in F --out F --trace 0|1               km_host pack's batch list with the trace column set
  input    --set DIR --in-bin F --batches F         km_host's packed bytes = the model's packer's, batch by batch
  flip     --set DIR --gen DIR --out DIR --json F   choose one bit of an image cell whose flip changes a CALL, write the
                                                    flipped database and what the model makes of it
  records  --set DIR --expect DIR --db DIR --batches F --out-bin F --counters F --trace 0|1 [--flip F]
  text     --lines F --oracle F --oracle-sha F --n N --trace 0|1 [--flip F]     km_host classify's output
  host     --calls F --counters F --expect DIR --db DIR --set DIR --trace 0|1 [--flip F]    its record files and tallies

EXPECTED VALUES never come from the simulation. They are ref/perf_set.py's cases (the model on the full index; per batch, with
the lookup and line counts), the records ref/expect_cut.py made earlier for the whole 1 M cut, which must agree with them, and the
stored output of Kraken 2, whose sha256 is committed under evidence/gate0/model_vs_oracle/.
With --flip the same comparisons run against the same unflipped expected values and must find exactly the fragments that the model
finds when it reads the flipped image, with exactly those records. Any other finding fails there too.
Exit 0 and a last line "OK <command> ..." or exit 1 and "FAIL ..." lines.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

import numpy as np

_SW = Path(__file__).resolve().parent
for _p in (str(_SW), str(_SW.parent / "ref")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import km_check  # noqa: E402
import km_load  # noqa: E402
from expect_cut import Expected, load_expected  # noqa: E402
from kmer import vecfmt  # noqa: E402
from kmer.classify import Params, classify_fragment, output_line  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402

PARAMS = Params(minimum_hit_groups=vecfmt.MIN_HIT_GROUPS, t_max=vecfmt.T_MAX)
CELLS = 16                              # cells of 32 bits in an image line


class Failed(Exception):
    pass


def need(ok, msg: str) -> None:
    if not ok:
        raise Failed(msg)


# ------------------------------------------------------------------------------------------------ inputs

def read_batches(path) -> list[tuple[int, int, int]]:
    out = [tuple(map(int, ln.split())) for ln in Path(path).read_text().splitlines()]
    need(out and all(len(b) == 3 for b in out), f"{path}: not lines of 'n_frags n_bytes trace'")
    return out


def load_cases(set_dir) -> list[dict]:
    return json.loads((Path(set_dir) / "cases.json").read_text())["cases"]


def split_cases(cases: list[dict], batches) -> list[list[dict]]:
    need(sum(b[0] for b in batches) == len(cases), f"the batches hold {sum(b[0] for b in batches)} fragments, the set {len(cases)}")
    out, at = [], 0
    for n, _, _ in batches:
        out.append(cases[at:at + n])
        at += n
    return out


def check_input(cases: list[dict], data: bytes, batches) -> None:
    at = 0
    for k, cs in enumerate(split_cases(cases, batches)):
        want = b"".join(bytes.fromhex(c["fragment_hex"]) for c in cs)
        need(batches[k][1] == len(want), f"input: batch {k}: km_host packed {batches[k][1]} bytes, the model {len(want)}")
        need(data[at:at + len(want)] == want, f"input: batch {k}: km_host's bytes differ from the model's packer")
        at += len(want)
    need(at == len(data), f"input: {len(data) - at} bytes after the last batch")


def prefix(whole: Expected, cases: list[dict]) -> Expected:
    """The first fragments of a whole cut's expected values, and the proof that the set's cases are the same fragments."""
    n, own = len(cases), km_check.expected_of_cases(cases)
    e = Expected(n, own.counts, whole.calls[:16 * n], whole.chan_mask[:n], np.array(whole.trace_bin[:8 * int(whole.trace_off[n])]),
                 whole.trace_off[:n + 1])
    need(e.calls == own.calls and np.array_equal(e.trace_bin, own.trace_bin) and np.array_equal(e.trace_off, own.trace_off)
         and np.array_equal(e.chan_mask, own.chan_mask), "the model's two sets of expected values differ (perf_set, expect_cut)")
    return e


# ------------------------------------------------------------------------------------------------ the records

def renumber(calls: bytes, first: int) -> bytes:
    a = np.frombuffer(calls, "<u4", count=len(calls) // 16 * 4).reshape(-1, 4).copy()
    a[:, 0] += first
    return a.tobytes()


def judge_records(out: bytes, js: dict, batches, cases: list[dict], whole: Expected, trace: bool):
    """-> (findings, (kind, mismatch) with fragments counted over the pass, CALL records, TRACE part). Findings: everything that is
    wrong besides single records."""
    bad, mis, calls_all, trace_all, counters = [], [], [], [], []
    unl = js.get("unloaded_reads")
    if unl != [0, 0, 0, 0]:
        bad.append(f"unloaded_reads is {unl}: the engine read lines that the model never reads")
    bs = js["batches"]
    if len(bs) != len(batches):
        return [*bad, f"{len(bs)} batches in the counters, not {len(batches)}"], mis, b"", b""
    if sum(b["out_bytes"] for b in bs) != len(out):
        bad.append(f"{len(out)} record bytes, the batches count {sum(b['out_bytes'] for b in bs)}")
    at = first = 0
    for k, (b, cs) in enumerate(zip(bs, split_cases(cases, batches))):
        exp, c = km_check.expected_of_cases(cs), km_check.host_counters(b)
        counters.append(c)
        calls, tr = km_check.split_stream(out[at:at + b["out_bytes"]], trace)
        f = km_check.check_framing(calls, tr, c, len(cs)) + list(km_check.check_flags(calls, c).values()) \
            + km_check.check_counts(c, exp) + km_check.check_status(b["status"], b["kb_status"])
        if (b["n_frags"], b["trace"]) != (len(cs), int(trace)):
            f.append(f"ran with {b['n_frags']} fragments and trace {b['trace']}")
        bad += [f"batch {k}: {x}" for x in f]
        for kind, ms in (("CALL", km_check.check_calls(calls, exp)), ("TRACE", km_check.check_trace(tr, exp) if trace else [])):
            mis += [(kind, km_check.Mismatch(m.frag + first, m.got, m.want, m.channels)) for m in ms]
        calls_all.append(renumber(calls, first))
        trace_all.append(tr or b"")
        at += b["out_bytes"]
        first += len(cs)
    calls, tr = b"".join(calls_all), b"".join(trace_all)
    bad += [f"pass: {x}" for x in km_check.check_counts(km_check.aggregate(counters), whole)]
    # the same records against the whole cut's expected values, made in another run of the model
    again = [("CALL", m.frag) for m in km_check.check_calls(calls, whole)]
    again += [("TRACE", m.frag) for m in (km_check.check_trace(tr, whole) if trace else [])]
    if sorted(again) != sorted((k, m.frag) for k, m in mis):
        bad.append("the comparisons with the two sets of expected values disagree")
    return bad, mis, calls, tr


def judge_flip(flip: dict, mis, batches, trace: bool, ref: km_check.Reference) -> list[str]:
    """The mismatches of a run on the flipped image: exactly the model's. With TRACE the place found from the returned records
    must be the flipped line. Judged from the records and km_check.locate's result, never from km_check's text."""
    bad = []
    first_of = np.repeat(np.cumsum([0, *(b[0] for b in batches)])[:-1], [b[0] for b in batches]).tolist()
    want, reads = {}, {p["frag"]: p["channels"] for p in flip["fragments"]}
    for p in flip["fragments"]:
        i = p["frag"]
        if p["call_changes"]:
            want[i, "CALL"] = (i - first_of[i]).to_bytes(4, "little") + bytes.fromhex(p["call_hex"])[4:]
        if trace and p["trace_changes"]:
            want[i, "TRACE"] = bytes.fromhex(p["trace_hex"])
    got = {(m.frag, kind): m for kind, m in mis}
    if len(got) != len(mis) or set(got) != set(want):
        bad.append(f"flip: the checker names {sorted(got)}, the model {sorted(want)}")
    for k, m in got.items():
        if k in want and m.got != want[k]:
            bad.append(f"flip: fragment {k[0]}: the {k[1]} record is not the one the model makes from the flipped image")
        if k[0] in reads and m.channels != reads[k[0]]:
            bad.append(f"flip: fragment {k[0]}: the checker lists channels {m.channels}, it reads {reads[k[0]]}")
        if k[1] == "TRACE":
            at = km_check.locate(ref, k[0], m.got, m.want)
            if at.channel != flip["channel"] or not at.first_line <= flip["line"] <= at.last_line:
                bad.append(f"flip: fragment {k[0]}: the TRACE locates {at}, the flip is in channel {flip['channel']} line {flip['line']}")
    if (flip["victim"], "CALL") not in got:
        bad.append(f"flip: fragment {flip['victim']}: its CALL is not reported")
    return bad


# ------------------------------------------------------------------------------------------------ the flipped bit

def end_cell(sdb, ch: int, home: int, probed: int) -> tuple[int, int, int]:
    """(line, cell in the line, value) of the cell at which a lookup ended."""
    cell = home + probed - 1
    return cell // CELLS - sdb.layout.slice(ch)[0], cell % CELLS, sdb.read_cell(ch, cell)


def flipped(sdb, ch: int, line: int, cell: int, bit: int):
    """A context in which the image of channel ch has that one bit flipped."""
    class Ctx:
        def __enter__(self):
            self.old = sdb.images[ch][line]
            sdb.images[ch][line] = (int.from_bytes(self.old, "little") ^ 1 << 32 * cell + bit).to_bytes(64, "little")

        def __exit__(self, *exc):
            sdb.images[ch][line] = self.old
    return Ctx()


def model_of(sdb, case: dict):
    mates = vecfmt.parse_fragment(case["fragment_hex"])
    res = classify_fragment(sdb, mates, PARAMS)
    return res, vecfmt.expected_for(sdb.layout, res, case["paired"], None)


def choose_flip(sdb, cases: list[dict]) -> dict:
    """One taxon bit of a cell that a lookup ends at, such that the model's CALL of that fragment changes. The flipped taxon is
    a node of the set's taxonomy. The fragment reads all four channels, the cell is in channel 0 or 3 (not in SUSPECTS, which
    km_check names whatever happened) and not in the channel of the fragment's first lookup: neither the list of channels nor
    a fixed guess gives the channel away."""
    nodes, vmask, f = set(sdb.taxonomy.parent) - {0}, (1 << sdb.value_bits) - 1, None

    def candidates():
        for i, c in enumerate(cases):
            e = c["expected"]
            if not e["classified"] or len({x[0] for x in e["lookups"]}) != 4:
                continue
            for (ch, _l, probed), home in zip(e["lookups"], e["lookup_home"], strict=True):
                line, cell, val = end_cell(sdb, ch, home, probed)
                if ch in km_check.SUSPECTS or ch == e["lookups"][0][0] or not val & vmask:
                    continue
                for bit in range(sdb.value_bits):
                    if (val & vmask) ^ 1 << bit in nodes:
                        yield i, dict(victim=i, channel=ch, line=line, cell=cell, bit=bit, cell_before=val, cell_after=val ^ 1 << bit)

    with vecfmt.patched_lookup():
        for i, x in candidates():
            with flipped(sdb, x["channel"], x["line"], x["cell"], x["bit"]):
                g = model_of(sdb, cases[i])[1]
            if g["call_hex"] != cases[i]["expected"]["call_hex"] and not g["escalate"]:
                f = x
                break
        need(f, "flip: no taxon bit in this set changes a CALL")
        f["fragments"], f["readers"] = [], []
        ext = (f["line"] + sdb.layout.slice(f["channel"])[0]) * CELLS + f["cell"]
        with flipped(sdb, f["channel"], f["line"], f["cell"], f["bit"]):
            for i, c in enumerate(cases):
                e = c["expected"]
                if not any(ch == f["channel"] and home <= ext < home + n
                           for (ch, _l, n), home in zip(e["lookups"], e["lookup_home"], strict=True)):
                    continue
                f["readers"].append(i)
                res, g = model_of(sdb, c)
                need(sorted(zip(map(tuple, g["lookups"]), g["lookup_home"])) == sorted(zip(map(tuple, e["lookups"]), e["lookup_home"])),
                     "flip: the lookups change")
                need(g["escalate"] == e["escalate"], "flip: a fragment escalates: km_host would ask the model with the good index")
                call, tr = g["call_hex"] != e["call_hex"], g["trace_hex"] != e["trace_hex"]
                if call or tr:
                    f["fragments"].append(dict(frag=i, call_changes=call, trace_changes=tr, call_hex=g["call_hex"],
                                               call_hex_before=e["call_hex"], trace_hex="".join(g["trace_hex"]),
                                               channels=sorted({x[0] for x in e["lookups"]}),
                                               line=output_line(sdb, "@", c["seq_lens"], res)))
    return f


def write_flipped(src: Path, dst: Path, f: dict) -> None:
    """A copy of tbprep's database directory with the bit flipped."""
    shutil.copytree(src, dst)
    p, n = dst / f"img_c{f['channel']}.txt", 0
    rows = p.read_text().splitlines()
    for k, ln in enumerate(rows):
        a, d = ln.split()
        if int(a, 16) == f["line"]:
            new = int(d, 16) ^ 1 << 32 * f["cell"] + f["bit"]
            need(new >> 32 * f["cell"] & 0xFFFFFFFF == f["cell_after"], "flip: the image's cell is not the model's")
            rows[k] = f"{a} {new:0128x}"
            n += 1
    need(n == 1, f"flip: {n} rows for line {f['line']} of channel {f['channel']}")
    p.write_text("\n".join(rows) + "\n")


# ------------------------------------------------------------------------------------------------ the text

def judge_text(got: bytes, oracle: bytes, trace: bool, flip: dict | None) -> int:
    """km_host's lines against the oracle's first lines (columns 1-4, all five with TRACE). -> number of lines."""
    cut = (lambda x: x) if trace else (lambda x: x.rsplit(b"\t", 1)[0])
    want = [cut(ln) for ln in oracle.splitlines()]
    need(got.endswith(b"\n"), "text: no newline at the end")
    lines = got.split(b"\n")[:-1]
    need(len(lines) == len(want), f"text: {len(lines)} lines, the oracle has {len(want)}")
    diff = [i for i, (a, b) in enumerate(zip(lines, want)) if a != b]
    if flip is None:
        need(not diff, f"text: {len(diff)} lines differ from the oracle's; first line {diff[:1]}: "
                       f"{lines[diff[0]][:200] if diff else b''!r}, oracle {want[diff[0]][:200] if diff else b''!r}")
        return len(lines)
    exp = {}
    for p in flip["fragments"]:
        c = p["line"].encode("latin-1").split(b"\t")
        c[1] = want[p["frag"]].split(b"\t")[1]                  # the read's name, as the oracle prints it
        ln = cut(b"\t".join(c))
        if ln != want[p["frag"]]:
            exp[p["frag"]] = ln
    need({i: lines[i] for i in diff} == exp and exp, f"text: lines {diff} differ from the oracle's, the model expects {sorted(exp)}")
    return len(lines)


def oracle_head(path, sha_file, n: int) -> bytes:
    """The first n lines of a stored oracle output, after its sha256 has been compared with the committed one."""
    want = dict(reversed(ln.split()) for ln in Path(sha_file).read_text().splitlines())
    h, head, left = hashlib.sha256(), b"", n
    with open(path, "rb") as f:
        while left and (ln := f.readline()):
            h.update(ln)
            head += ln
            left -= 1
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    need(h.hexdigest() == want[Path(path).name], f"{path}: sha256 {h.hexdigest()} is not the committed one ({sha_file})")
    need(not left, f"{path}: fewer than {n} lines")
    return head


# ------------------------------------------------------------------------------------------------ commands

def cmd_extid(a) -> str:
    return f"{km_load.write_extid(K2Db(a.db), a.out)} nodes"


def cmd_batches(a) -> str:
    b = read_batches(a.inp)
    need(all(x[2] == 0 for x in b), "km_host pack wrote a trace column that is not 0")
    Path(a.out).write_text("".join(f"{n} {y} {a.trace}\n" for n, y, _ in b))
    return f"{len(b)} batches, trace {a.trace}"


def cmd_input(a) -> str:
    cases, b = load_cases(a.set), read_batches(a.batches)
    need(len(b) == 2, f"{len(b)} batches, not 2")
    data = Path(a.in_bin).read_bytes()
    check_input(cases, data, b)
    return f"{len(cases)} fragments, {len(data)} bytes in {len(b)} batches equal the model's packer"


def cmd_flip(a) -> str:
    sdb = vecfmt.SparseDb(Path(a.set) / "db")
    f = choose_flip(sdb, load_cases(a.set))
    write_flipped(Path(a.gen) / "db", Path(a.out), f)
    Path(a.json).write_text(json.dumps(f, indent=1, sort_keys=True) + "\n")
    return (f"channel {f['channel']} line {f['line']} cell {f['cell']} bit {f['bit']} (taxon bit): {len(f['readers'])} fragments read it; the "
            f"model changes the CALL of {[p['frag'] for p in f['fragments'] if p['call_changes']]}, the TRACE of "
            f"{[p['frag'] for p in f['fragments'] if p['trace_changes']]}")


def _flip(a) -> dict | None:
    return json.loads(Path(a.flip).read_text()) if a.flip else None


def cmd_records(a) -> str:
    cases, batches, trace, flip = load_cases(a.set), read_batches(a.batches), a.trace == 1, _flip(a)
    need(all(b[2] == a.trace for b in batches), f"the batch list does not say trace {a.trace}")
    whole = prefix(load_expected(a.expect, a.db), cases)
    out, js = Path(a.out_bin).read_bytes(), json.loads(Path(a.counters).read_text())
    bad, mis, _calls, _tr = judge_records(out, js, batches, cases, whole, trace)
    ref = km_check.Reference.of_cases(Path(a.set) / "db", cases)     # the good image
    where = km_check.Locator(ref, [m for kind, m in mis if kind == "TRACE"] if trace else None)
    for kind, m in mis[:20]:
        print(f"MISMATCH {kind} {km_check.describe(m, where)}")
    bad += judge_flip(flip, mis, batches, trace, ref) if flip else [f"{len(mis)} records differ from the expected ones"] if mis else []
    if bad:
        raise Failed("\n".join(bad))
    c = whole.counts
    what = (f"0 mismatches in {len(cases)} CALL records" + (f" and {len(whole.trace_bin) // 8} TRACE and END records" if trace else "")) \
        if not flip else (f"flip: the checker names fragments {sorted({m.frag for _, m in mis})}, "
                          f"the returned TRACE locates channel {flip['channel']} line {flip['line']}, the flipped one: "
                          f"{sum(p['call_changes'] for p in flip['fragments'])} CALL records"
                          + (f", {sum(p['trace_changes'] for p in flip['fragments'])} TRACE parts" if trace else "")
                          + ", exactly the model's on the flipped image")
    cyc = [b["ENG_CYC"] for b in js["batches"]]
    return (f"{what}; counts exact (bases {c['bases']}, lookups {c['lookups']}, lines {c['lines']}); unloaded reads 0; no error bit; "
            f"{c['classified']} classified, {c['escalated']} escalated; ENG_CYC {cyc}")


def cmd_text(a) -> str:
    n = judge_text(Path(a.lines).read_bytes(), oracle_head(a.oracle, a.oracle_sha, a.n), a.trace == 1, _flip(a))
    cols = "all five columns" if a.trace else "columns 1-4"
    return f"{n} lines, {cols}, " + ("differ from the oracle only where the model on the flipped image does" if a.flip else "equal the oracle's")


def cmd_host(a) -> str:
    """classify's own files: the records renumbered over the pass, its tallies."""
    cases, flip = load_cases(a.set), _flip(a)
    whole, js = prefix(load_expected(a.expect, a.db), cases), json.loads(Path(a.counters).read_text())
    calls = bytearray(whole.calls)
    tr = [whole.trace(i) for i in range(whole.n)]
    for p in flip["fragments"] if flip else ():
        calls[16 * p["frag"] + 4:16 * p["frag"] + 16] = bytes.fromhex(p["call_hex"])[4:]
        tr[p["frag"]] = bytes.fromhex(p["trace_hex"])
    need(Path(a.calls).read_bytes() == bytes(calls), "host: --calls differs from the expected CALL records")
    if a.trace:
        need(Path(a.calls + ".trace").read_bytes() == b"".join(tr), "host: --calls.trace differs from the expected TRACE records")
    s = km_check.record_sums(bytes(calls))
    got = {k: js[k] for k in ("n_frags", "classified_by_card", "escalate", "malformed", "oversize", "probe_overrun", "error_bits")}
    want = dict(n_frags=len(cases), classified_by_card=s["classified"], escalate=s["escalated"], malformed=0, oversize=0, probe_overrun=0, error_bits=0)
    need(got == want, f"host: tallies {got}, not {want}")
    return f"km_host's record files and tallies as expected ({s['classified']} classified, {s['escalated']} escalated)"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, *req, opt=()):
        p = sub.add_parser(name)
        for r in req:
            kw = {"type": int} if r in ("--n", "--trace") else {}
            p.add_argument(r, required=True, **({"dest": "inp"} if r == "--in" else {}), **kw)
        for o in opt:
            p.add_argument(o)
    add("extid", "--db", "--out")
    add("batches", "--in", "--out", "--trace")
    add("input", "--set", "--in-bin", "--batches")
    add("flip", "--set", "--gen", "--out", "--json")
    add("records", "--set", "--expect", "--db", "--batches", "--out-bin", "--counters", "--trace", opt=("--flip",))
    add("text", "--lines", "--oracle", "--oracle-sha", "--n", "--trace", opt=("--flip",))
    add("host", "--calls", "--counters", "--expect", "--db", "--set", "--trace", opt=("--flip",))
    a = ap.parse_args(argv)
    try:
        msg = globals()[f"cmd_{a.cmd}"](a)
    except Failed as e:
        for ln in str(e).splitlines():
            print(f"FAIL {a.cmd}: {ln}")
        return 1
    print(f"OK {a.cmd}: {msg}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
