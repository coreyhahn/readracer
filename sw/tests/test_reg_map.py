# SPDX-License-Identifier: Apache-2.0
"""Every register offset and bit constant of sw/host/dev.h, and of km_card.py, against the RTL packages, by parsing the sources
(Gate 2 Task 11b; review of Task 11, M5). dev.h's stub uses the same constants as km_host, so a wrong one shows in no stub test.

A name that this file does not know how to judge fails: a constant added on the host side needs a line here."""
import ast
import re
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2]
DEV_H, KM_CARD = CORE / "sw" / "host" / "dev.h", CORE / "sw" / "km_card.py"
PKG, BUF_PKG = CORE / "rtl" / "km_pkg.sv", CORE / "rtl" / "km_buf_pkg.sv"
# in the host tools but in no package: docs/rtl.md 13.3's address map
KBUF_BAR, KBUF_MEM, OUT_RING = 0x10000, 0x4_0000_0000, 0x20_0000


def rtl_params(text) -> dict[str, int]:
    """Every localparam that is one literal, in a statement of one or of several."""
    text, out = re.sub(r"//.*", "", text), {}
    for body in re.findall(r"\blocalparam\b([^;]*);", text):
        for name, base, v in re.findall(r"(\w+)\s*=\s*(?:\d+'([hd]))?([0-9A-Fa-f_]+)\s*(?=,|$)", body):
            assert name not in out, f"{name} is declared twice"
            out[name] = int(v.replace("_", ""), 16 if base == "h" else 10)
    return out


RTL = rtl_params(PKG.read_text()) | rtl_params(BUF_PKG.read_text())


def constants_of_dev_h(text) -> dict[str, int]:
    text, out = re.sub(r"//.*", "", text), {}

    def value(e):
        e = re.sub(r"(?<=[0-9A-Fa-f])(ull|u)\b", "", e.strip())
        e = re.sub(r"\b[A-Z]\w*\b", lambda m: str(out[m[0]]), e)
        assert re.fullmatch(r"[0-9A-Fa-fx+ ]+", e), e
        return sum(int(x, 0) for x in e.split("+"))
    [enum] = re.findall(r"enum\s*:\s*u32\s*\{(.*?)\}", text, re.S)
    items = [x for x in enum.split(",") if x.strip()]
    for stmt in re.findall(r"constexpr\s+u(?:32|64)\s+([^;]*);", text):
        items += [x for x in stmt.split(",") if x.strip()]
    for x in items:
        n, e = x.split("=")
        assert n.strip() not in out
        out[n.strip()] = value(e)
    return out


def mask(*names) -> int:
    return sum(1 << RTL[n] for n in names)


def error_bits(prefix) -> list[str]:
    """Every error bit of STATUS (named *_ERR) or KB_STATUS (from bit 8 up), so that one added to the RTL fails dev.h."""
    if prefix == "ST_":
        return [n for n in RTL if re.fullmatch(r"ST_\w+_ERR", n)]
    return [n for n, v in RTL.items() if n.startswith("KB_ST_") and v >= 8]


def names_of_dev_h(text, table) -> dict[str, int]:
    """dev.h's table of an error register: {name: bit}."""
    m = re.search(rf"\b{table}\[\] = \{{(.*?)\}};", re.sub(r"//.*", "", text), re.S)
    assert m, f"dev.h has no {table}"
    rows = re.findall(r'\{(\d+), "(\w+)"\}', m[1])
    assert len(rows) == m[1].count("{") == len({n for _, n in rows})
    return {n: int(b) for b, n in rows}


def problems_dev_h(text) -> list[str]:
    host = constants_of_dev_h(text)
    want = {"KB": KBUF_BAR, "KM_MAGIC": RTL["KM_MAGIC"], "KB_MAGIC": RTL["KB_ID_VALUE"], "KBUF_ADDR": KBUF_MEM, "KBUF_OUT": OUT_RING,
            "ST_BUSY": mask("ST_BUSY"), "ST_DONE": mask("ST_DONE"),
            "ST_ERRORS": mask(*error_bits("ST_")), "KBS_FLUSHING": mask("KB_ST_FLUSHING"), "KBS_ERRORS": mask(*error_bits("KB_ST_"))}
    bad = [f"{n} is missing" for n in want if n not in host]
    for n, v in host.items():
        w = want.get(n, RTL.get(n) if n.startswith("CSR_") else RTL[n] + KBUF_BAR if n.startswith("KB_") and n in RTL else None)
        if w != v:
            bad.append(f"{n} is {v:#x}, the RTL has {w if w is None else hex(w)}")
    for table, prefix in (("ST_ERROR_NAMES", "ST_"), ("KBS_ERROR_NAMES", "KB_ST_")):
        if (got := names_of_dev_h(text, table)) != (w := {n[len(prefix):]: RTL[n] for n in error_bits(prefix)}):
            bad.append(f"{table} is {got}, the RTL has {w}")
    return bad


def constants_of_km_card(text) -> dict[str, int]:
    """The module's integer constants, evaluated from its assignments without importing it."""
    out = {}

    def ev(node):
        e = ast.Expression(node)
        for x in ast.walk(e):
            if not isinstance(x, (ast.Expression, ast.Constant, ast.BinOp, ast.operator, ast.Name, ast.Load, ast.Tuple, ast.Call, ast.unaryop, ast.UnaryOp)):
                raise ValueError
        return eval(compile(e, "km_card", "eval"), {"__builtins__": {"range": range}}, out)
    for st in ast.parse(text).body:
        if not isinstance(st, ast.Assign) or len(st.targets) != 1:
            continue
        t = st.targets[0]
        names = [t] if isinstance(t, ast.Name) else list(t.elts) if isinstance(t, ast.Tuple) else []
        try:
            v = ev(st.value)
        except (ValueError, NameError, TypeError):
            continue
        vals = [v] if isinstance(t, ast.Name) else list(v)
        for n, x in zip(names, vals if len(vals) == len(names) else [None] * len(names)):      # None: km_card would not even import
            if isinstance(x, int):
                out[n.id] = x
    return out


def problems_km_card(text) -> list[str]:
    host = constants_of_km_card(text)
    want = {"KM_MAGIC": RTL["KM_MAGIC"], "KBUF_ID_VALUE": RTL["KB_ID_VALUE"], "KBUF_BAR": KBUF_BAR, "KBUF_MEM": KBUF_MEM, "IN_RING": KBUF_MEM,
            "OUT_RING": KBUF_MEM + OUT_RING, "NCH": RTL["NCH"]}
    want |= {n: v for n, v in RTL.items() if re.match(r"CSR_|ST_", n)}
    want |= {n: v for n, v in RTL.items() if n.startswith("KB_") and not n.startswith("KB_ST_") and n not in ("KB_ID_VALUE", "KB_UNMAPPED", "KB_QDEPTH")}
    bad = [f"{n} is missing" for n in want if n not in host]
    bad += [f"{n} is {host[n]:#x}, the RTL has {v:#x}" for n, v in want.items() if n in host and host[n] != v]
    bad += [f"{n} is in no package" for n in host if re.match(r"CSR_|KB_|ST_", n) and n not in want]
    # KB_STATUS bits: a dict literal
    m = re.search(r"KBUF_STATUS_BITS = (\{.*?\})", text, re.S)
    if ast.literal_eval(m[1]) != {n[len("KB_ST_"):]: v for n, v in RTL.items() if n.startswith("KB_ST_")}:
        bad.append("KBUF_STATUS_BITS differs from KB_ST_*")
    return bad


def test_dev_h():
    assert len(constants_of_dev_h(DEV_H.read_text())) >= 45
    assert problems_dev_h(DEV_H.read_text()) == []


@pytest.mark.parametrize("name,bit", (("ST_NEW_ERR", 12), ("KB_ST_NEW", 13)))
def test_an_error_bit_added_to_the_rtl_fails_dev_h(monkeypatch, name, bit):
    monkeypatch.setitem(RTL, name, bit)
    bad = problems_dev_h(DEV_H.read_text())
    assert len(bad) == 2 and "ERRORS is" in bad[0] and "ERROR_NAMES is" in bad[1]


def test_km_card():
    assert problems_km_card(KM_CARD.read_text()) == []


def test_ring_sizes():
    """KB_CAPS and the ring sizes are km_buf's own parameters, not the package's."""
    text, host = (CORE / "rtl" / "km_buf.sv").read_text(), constants_of_km_card(KM_CARD.read_text())
    lg = {n: int(re.search(rf"parameter int\s+{n}\s*=\s*(\d+)", text)[1]) for n in ("IN_LG", "OUT_LG")}
    assert "KB_CAPS:      rmux = {8'd0, 8'(KB_QDEPTH), 8'(OUT_LG), 8'(IN_LG)};" in text
    assert host["KBUF_CAPS_VALUE"] == lg["IN_LG"] | lg["OUT_LG"] << 8 | RTL["KB_QDEPTH"] << 16
    assert (host["IN_BEATS"], host["OUT_BEATS"]) == (1 << lg["IN_LG"], 1 << lg["OUT_LG"])


# ------------------------------------------------------------------------------ a wrong constant is found, whichever it is

HEX = r"0x[0-9A-Fa-f_]+"


def spots(text, names):
    """(name, start, end) of the literal that defines each name."""
    for n in names:
        for m in re.finditer(rf"\b{n}\s*=\s*(?:KB \+ )?({HEX}|\d+)(?:ull|u)?\b", text):
            yield n, m.start(1), m.end(1)


def test_every_wrong_constant_of_dev_h_is_found():
    text = DEV_H.read_text()
    names = [n for n in constants_of_dev_h(text)]
    seen = set()
    for n, a, b in spots(text, names):
        v = int(text[a:b], 0)
        assert problems_dev_h(text[:a] + hex(v ^ 4) + text[b:]), n
        seen.add(n)
    assert seen == set(names)
    for m in re.finditer(r'\{(\d+), "(\w+)"\}', text):            # the bits and names of the error tables
        assert problems_dev_h(text[:m.start(1)] + str(int(m[1]) + 1) + text[m.end(1):]), m[0]
        assert problems_dev_h(text[:m.start(2)] + "X" + text[m.start(2):]), m[0]


@pytest.mark.parametrize("line", [ln for ln in KM_CARD.read_text().splitlines() if re.match(r"(CSR|KB|ST)_\w+(, \w+)* = ", ln)])
def test_every_wrong_constant_of_km_card_is_found(line):
    text = KM_CARD.read_text()
    assert text.count(line + "\n") == 1
    left, right = line.split("#")[0].rstrip().split(" = ")
    lits = list(re.finditer(rf"{HEX}|\b\d+\b", right))
    assert lits
    for m in lits:
        new = right[:m.start()] + hex(int(m[0], 0) + 4) + right[m.end():]
        assert problems_km_card(text.replace(line + "\n", f"{left} = {new}\n")), (line, m[0])
