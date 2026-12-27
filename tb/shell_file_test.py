# SPDX-License-Identifier: Apache-2.0
"""File mode of tb_km_shell (kmer Gate 2 Task 4), tested the way Task 11 uses it.

usage: kmpy tb/shell_file_test.py <Vtb_km_shell> <tb/gen> <work dir>      (make -C tb shell_file)

Per set (real, paired): three batches written as `km_host pack` writes them (concatenated, unpadded): the first half with
TRACE, an empty batch, the second half without. The simulated records must equal the committed vectors byte for byte, and
the counters JSON, read with km_check.host_counters, must give FRAGS_IN, CALLS_OUT and LOOKUPS of the vectors.
Then one bit of an image cell that a lookup of the first half reads is flipped in a copy of the database: the
testbench must still end with PASS (it compares nothing in file mode), and the record comparison must find that fragment.
The TRACE batch is compared, because a single wrong taxon can leave the CALL record unchanged (one vote among many).
Last line: "FILE MODE 4/4 PASS".
"""
import json
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sw"))
import km_check  # noqa: E402


def cases(path):
    for ln in path.read_text().splitlines():
        t = ln.split()
        if not t or t[0].startswith("#"):
            continue
        nt = int(t[6])
        lk = list(map(int, t[8 + nt:]))
        yield {"name": t[0], "frag": bytes.fromhex(t[4]), "call": bytes.fromhex(t[5]),
               "trace": b"".join(map(bytes.fromhex, t[7:7 + nt])), "lookups": list(zip(lk[0::3], lk[1::3], lk[2::3]))}


def simulate(binary, db, batches, d):
    d.mkdir(parents=True, exist_ok=True)
    (d / "in.bin").write_bytes(b"".join(c["frag"] for b, _ in batches for c in b))
    (d / "batches").write_text("".join(f"{len(b)} {sum(len(c['frag']) for c in b)} {t}\n" for b, t in batches))
    cmd = [binary, f"+in_bin={d}/in.bin", f"+batches={d}/batches", f"+db={db}", f"+out_bin={d}/out.bin",
           f"+counters={d}/counters.json", "+verilator+seed+1"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    (d / "sim.log").write_text(" ".join(cmd) + "\n" + r.stdout + r.stderr)
    if r.returncode or "\nPASS tb_km_shell file " not in r.stdout:
        sys.exit(f"FAIL {d.name}: the simulation did not pass:\n{(r.stdout + r.stderr)[-600:]}")
    return (d / "out.bin").read_bytes(), json.loads((d / "counters.json").read_text())


def expected(b, trace):
    return [(c["trace"] if trace else b"") + struct.pack("<I", i) + c["call"][4:] for i, c in enumerate(b)]


def main():
    binary, gen, work = str(Path(sys.argv[1]).resolve()), Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="run_", dir=work))          # a new directory per run, nothing is removed
    ok = 0
    for name in ("real", "paired"):
        cs = list(cases(gen / name / "cases.txt"))
        half = len(cs) // 2
        batches = [(cs[:half], 1), ([], 0), (cs[half:], 0)]
        want = [expected(b, t) for b, t in batches]
        # +db takes the set directory (with db/ below it) or the database directory
        out, js = simulate(binary, gen / name if name == "real" else gen / name / "db", batches, work / name)
        assert out == b"".join(b"".join(w) for w in want), f"{name}: records differ"
        at = 0
        for (b, t), w, j in zip(batches, want, js["batches"], strict=True):
            c = km_check.host_counters(j)
            assert j["out_bytes"] == sum(map(len, w)) and j["n_frags"] == c["FRAGS_IN"] == c["CALLS_OUT"] == len(b), j
            assert c["LOOKUPS"] == [sum(x[0] == ch for y in b for x in y["lookups"]) for ch in range(4)], (name, c["LOOKUPS"])
            assert not km_check.check_status(j["status"], j["kb_status"]), j
            calls, _ = km_check.split_stream(out[at:at + j["out_bytes"]], bool(t))
            assert len(calls) == 16 * len(b)
            at += j["out_bytes"]
        print(f"file mode {name}: {len(cs)} fragments, 3 batches, {len(out)} bytes equal to the vectors, counters equal")
        ok += 1

        # the flipped bit: bit 0 (taxon) of the cell at which the first lookup of a classified fragment ends
        csr = dict(ln.split()[:2] for ln in (gen / name / "db/csr.txt").read_text().splitlines())
        first = [0, *(int(csr[f"L{c}"], 16) for c in (1, 2, 3))]
        vic = next(c for c in cs[:half] if c["lookups"] and struct.unpack("<I", c["call"][4:8])[0])
        ch, home, cells = vic["lookups"][0]
        cell = home + cells - 1
        line = (cell >> 4) - first[ch]
        bad = work / f"{name}_flip_db"
        shutil.copytree(gen / name / "db", bad)
        img, n = (bad / f"img_c{ch}.txt").read_text().splitlines(), 0
        for k, ln in enumerate(img):
            t = ln.split()
            if len(t) == 2 and int(t[0], 16) == line:
                img[k] = f"{t[0]} {int(t[1], 16) ^ (1 << 32 * (cell & 15)):0128x}"
                n += 1
        assert n == 1, f"line {line} of channel {ch}: {n} rows"
        (bad / f"img_c{ch}.txt").write_text("\n".join(img) + "\n")
        out, js = simulate(binary, bad, batches, work / f"{name}_flip")
        calls, tr = km_check.split_stream(out[:js["batches"][0]["out_bytes"]], True)
        ends = [0, *(8 * int(e) + 8 for e in km_check._ends(tr)[1])]
        got = [tr[ends[i]:ends[i + 1]] + calls[16 * i:16 * i + 16] for i in range(half)]
        diff = [cs[i]["name"] for i in range(half) if got[i] != want[0][i]]
        n_call = sum(got[i][-16:] != want[0][i][-16:] for i in range(half))
        assert vic["name"] in diff, f"{name}: a flipped bit in channel {ch} line {line} changed {diff}, not {vic['name']}"
        print(f"file mode {name} with bit 0 of cell {cell & 15}, channel {ch} line {line} flipped: the testbench passes, "
              f"{len(diff)} of {half} fragments differ ({n_call} in the CALL record), {vic['name']} among them")
        ok += 1
    print(f"FILE MODE {ok}/4 PASS")


if __name__ == "__main__":
    main()
