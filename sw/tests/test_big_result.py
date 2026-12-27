# SPDX-License-Identifier: Apache-2.0
"""sw/big/result.py and docs/media/sample/composition.py on made-up numbers."""
import csv
import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2]


def load(path):
    spec = importlib.util.spec_from_file_location(Path(path).stem, CORE / path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


R, M = load("sw/big/result.py"), load("docs/media/sample/composition.py")
N = 133_229_485


def test_crossing_is_the_published_one():
    """breakeven.py's lines of 2026-12-25: 91.18 + 0.0414 N against 1.23 + 0.9189 N cross at 102.5 M."""
    def k(n):
        return 1.23 + 0.9189 * n / 1e6
    x = R.crossing(N, 16e6, 91.18 + 0.0414 * N / 1e6, k(N), k(16e6), 0.0414e-6)
    assert x / 1e6 == pytest.approx(102.5, abs=0.05) and R.crossing(N, 16e6, 1, 2, 2, 1e-9) is None


def test_verdict():
    k = [120, 121, 130]
    assert R.verdict([96, 97, 98], k, 112).startswith("CONFIRMED") and "SLOWER" not in R.verdict([96, 97, 98], k, 112)
    assert R.verdict([96, 97, 98], k, 122).startswith("CONFIRMED") and "SLOWER than Kraken 2's median of 121" in R.verdict([96, 97, 98], k, 122)
    assert R.verdict([96, 97, 120], k, 1).startswith("NOT DECIDED") and R.verdict([96, 97, 122], k, 1).startswith("NOT DECIDED")
    assert R.verdict([125, 126, 127], k, 1).startswith("REFUTED") and R.verdict([1, 121, 127], k, 1).startswith("REFUTED")


def made(tmp_path, k32=16.9, valid=True, card=96, five=112, quiet=True, session=1, five_valid=True):
    def write(p, rs):
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", newline="") as f:
            w = csv.DictWriter(f, rs[0])
            w.writeheader()
            w.writerows(rs)
    d = tmp_path / "s" / "first_run"
    d.mkdir(parents=True)
    one = {"valid": valid, "first": True, "pairs": N, "quiet": quiet, "trace": False}
    for i in (1, 2, 3):
        (d / f"first_{i}.json").write_text(json.dumps({**one, "whole_s": card + i}))
    (d / "first_columns_1_to_5.json").write_text(json.dumps({**one, "whole_s": five, "trace": True, "valid": five_valid}))
    (d / "later.json").write_text(json.dumps({**one, "whole_s": 40, "first": False}))
    write(tmp_path / "s" / "measure" / "runs.csv", [{"valid": 1, "trace": t, "e2e_s": 5.5, "quiet": 1} for t in (0, 0, 0, 1)])
    (tmp_path / "s" / "measure" / "session.json").write_text(json.dumps({"valid": session}))
    for d, rs in (("b", [(16, N, 123)]), ("c", [(16, 16_000_000, 15.9), (32, 16_000_000, k32)])):
        write(tmp_path / d / "runs.csv", [{"threads": t, "sequences": n, "wall_s": s + i / 10, "quiet": "yes", "frozen": "no"} for t, n, s in rs for i in range(3)])
    return [str(tmp_path / x) for x in "sbc"]


def test_main(tmp_path, capsys):
    assert R.main(*made(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "CONFIRMED" in out and "crossing 104.5 M" in out and "PROVISIONAL" not in out


def test_against_the_card_and_not_quiet(tmp_path, capsys):
    assert R.main(*made(tmp_path / "x", card=126, five=140)) == 0
    out = capsys.readouterr().out
    assert "REFUTED" in out and "SLOWER" in out and "EXTRAPOLATED" in out
    assert R.main(*made(tmp_path / "y", quiet=False)) == 0
    out = capsys.readouterr().out
    assert "\nPROVISIONAL: CONFIRMED" in out and "\nPROVISIONAL: crossing" in out


def test_the_range_pairs_fastest_with_slowest(tmp_path, capsys):
    """MEASUREMENT.md, as breakeven.py: the low end has the card's fastest and Kraken 2's slowest at both sizes."""
    R.main(*made(tmp_path))
    c = 5.5 / N
    lo, hi = R.crossing(N, 16e6, 97, 123.2, 16.1, c), R.crossing(N, 16e6, 99, 123, 15.9, c)
    assert f"({lo / 1e6:.1f} M-{hi / 1e6:.1f} M)" in capsys.readouterr().out and lo < hi


def test_no_verdict_from_a_void_session(tmp_path):
    with pytest.raises(SystemExit, match="void"):
        R.main(*made(tmp_path / "a", session=0))
    with pytest.raises(SystemExit, match="first_columns_1_to_5"):       # one difference voids the session
        R.main(*made(tmp_path / "b", five_valid=False))
    d = made(tmp_path / "c")
    (Path(d[0]) / "first_run" / "first_columns_1_to_5.json").unlink()
    with pytest.raises(SystemExit, match="no first_columns_1_to_5"):
        R.main(*d)


def test_no_verdict(tmp_path, capsys):
    assert R.main(*made(tmp_path / "x", k32=15)) == 1 and "NO VERDICT" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="not valid"):
        R.main(*made(tmp_path / "y", valid=False))


def test_composition(tmp_path, monkeypatch):
    tree = [(1, 1, "no rank", "root"), (131567, 1, "cellular root", "cellular organisms"), (2, 131567, "domain", "Bacteria"), (1239, 2, "phylum", "Bacillota"),
            (1578, 1239, "genus", "Lactobacillus"), (1579, 1578, "species", "L. acidophilus"), (1580, 1579, "strain", "L. acidophilus 1"), (2759, 131567, "domain", "Eukaryota"),
            (4751, 2759, "kingdom", "Fungi"), (4930, 4751, "genus", "Saccharomyces"), (9605, 2759, "genus", "Homo"), (9606, 9605, "species", "Homo sapiens"),
            (10239, 1, "acellular root", "Viruses"), (99, 2, "species", "bacterium <x> & co")]
    dump = tmp_path / "taxdmp.zip"          # NCBI's format: fields \t|\t, end of line \t|
    with zipfile.ZipFile(dump, "w") as z:
        z.writestr("nodes.dmp", "".join(f"{t}\t|\t{p}\t|\t{r}\t|\t\t|\t8\t|\n" for t, p, r, _n in tree))
        z.writestr("names.dmp", "".join(f"{t}\t|\tother {t}\t|\t\t|\tsynonym\t|\n{t}\t|\t{n}\t|\t\t|\tscientific name\t|\n" for t, _p, _r, n in tree))
    n = {0: 40, 1580: 10, 1579: 20, 1578: 5, 1239: 5, 4930: 8, 9606: 2, 10239: 4, 1: 3, 99: 3}
    (tmp_path / "lines").write_text("".join(f"{'C' if t else 'U'}\tr\t{t}\t10|10\t\n" for t, k in n.items() for _ in range(k)))
    monkeypatch.setattr(M, "HERE", tmp_path)
    M.count(tmp_path / "lines", dump, "x", "A <title>", "Reads: x.\nLine 2", "read pairs")
    doc = json.loads((tmp_path / "x.json").read_text())
    assert {t: v[1] for t, v in doc["taxa"].items()} == {"1": "R", "131567": "R1", "2": "R2", "1239": "P", "1578": "G", "1579": "S", "1580": "S1", "2759": "R2", "4751": "R3",
                                                       "4930": "G", "9605": "G", "9606": "S", "10239": "R1", "99": "S"}
    M.names("x", dump)
    assert json.loads((tmp_path / "x.json").read_text()) == doc
    groups, genera, above = M.split(doc)
    assert groups == {"Unclassified": 40, "Bacillota": 40, "Fungi": 8, "Human": 2, "Viruses": 4, "Classified, above phylum level": 6}
    assert genera == {"Lactobacillus": 35, "Saccharomyces": 8, "Homo": 2} and above == 15 and doc["total"] == 100
    svg = M.draw(doc)
    assert "A &lt;title&gt;" in svg and "60.0 % classified, 40.0 % unclassified" in svg and "not abundances" in svg
    import xml.dom.minidom
    xml.dom.minidom.parseString(svg)
    (tmp_path / "lines").write_text("C\tr\t0\t1|1\t\n")
    with pytest.raises(SystemExit, match="line 1"):
        M.count(tmp_path / "lines", dump, "y", "t", "s", "reads")
