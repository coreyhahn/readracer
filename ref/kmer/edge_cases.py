# SPDX-License-Identifier: Apache-2.0
"""The hand-specified edge cases as DATA (``edge_rows``), the recipes that build their sequences from a database by
search, and the facts / expectations they assert (moved out of ref/gen_vectors.py)."""
from __future__ import annotations

import re

import numpy as np

from kmer import batch, classify, reads
from kmer.classify import AMBIG, MATE, Params, classify_fragment, resolve_tree
from kmer.scanner import BASE_CODE, minimizers
from kmer.vecfmt import BASES, GenerationError, T_MAX, revcomp

_M64 = (1 << 64) - 1

# ------------------------------------------------------------------------------- facts and expectations

OPS = {"==": lambda a, b: a == b, "!=": lambda a, b: a != b, ">=": lambda a, b: a >= b,
       "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, "<": lambda a, b: a < b}


def facts(db, res) -> dict:
    hc = res.hit_counts
    return {
        "lookups": len(res.lines_touched), "skipped": res.skipped_minhash, "repeats": res.repeats,
        "hit_groups": res.hit_groups, "distinct": len(hc), "kmers": res.minimizer_count,
        "kmers_hit": sum(hc.values()), "classified": int(res.oracle_call != 0), "escalate": int(res.escalate),
        "vote": resolve_tree(db.taxonomy, hc, res.minimizer_count, Params()),
        "max_probe": max((p for _f, p in res.lines_touched), default=0),
        "ambig": sum(1 for t in res.taxa if t == AMBIG), "border": sum(1 for t in res.taxa if t == MATE),
    }


def pred_ok(f: dict, where: dict) -> bool:
    for key, spec in where.items():
        m = re.fullmatch(r"(==|!=|>=|<=|>|<)\s*(-?\d+)", spec)
        if not m or key not in f:
            raise ValueError(f"bad predicate {key}: {spec!r}")
        if not OPS[m.group(1)](f[key], int(m.group(2))):
            return False
    return True


def token_facts(db, seqs: list[bytes], want_rc: bool = False) -> dict:
    """Facts computed from the scanner and the bytes alone, NOT from classify (an independent statement of what
    the token stream must contain; arch.md 6.1):
      ambig_indep   k-mers with a non-base among their last k - 1 bases (arch.md 3.7), counted from the bytes
      repeats_indep k-mers whose minimizer equals the previous non-ambiguous one of the SAME mate
      ambig_repeat / ambig_new  non-ambiguous k-mers that come right after an ambiguous run: how many are a
                    REPEAT of the minimizer before the run, and how many are a new minimizer (a LOOKUP or SKIP)
      border_same   1 if mate 1's last minimizer equals mate 2's first (the cache restarts at the border)
      minimizer_dup k-mers whose minimizer already occurred earlier in the same fragment
      distinct_min  number of distinct minimizers of the fragment
      first_last_same  1 if the first and the last non-ambiguous minimizer of mate 1 are equal (a read whose two
                    halves are each wholly inside one k-mer window, e.g. poly-A + poly-T: the pure halves share it)
      recur40       1 if every non-ambiguous minimizer of mate 1 equals the one 40 k-mers later (period 40)
      rc_invariant  (want_rc) 1 if the minimizer multiset of every mate equals that of its reverse complement"""
    k = int(db.opts.k)
    ambig = repeats = a_rep = a_new = dup = 0
    fl_same = rec40 = 0
    firsts, lasts, seen = [], [], set()
    rc_ok = 1
    for mate in seqs:
        bad = [i for i, c in enumerate(mate) if BASE_CODE[c] == 4]
        for st in range(max(0, len(mate) - k + 1)):
            if any(st + 1 <= i <= st + k - 1 for i in bad):
                ambig += 1
        last, after_ambig, mm = _M64, False, []
        for m, _pos in minimizers(mate, db.opts):
            if m is None:
                after_ambig = True
                continue
            if after_ambig:
                if m == last:
                    a_rep += 1
                else:
                    a_new += 1
                after_ambig = False
            if m == last:
                repeats += 1
            last = m
            dup += m in seen
            seen.add(m)
            mm.append(m)
        if len(seqs) and mate is seqs[0]:
            fl_same = int(bool(mm) and mm[0] == mm[-1])
            rec40 = int(len(mm) > 40 and all(mm[i] == mm[i + 40] for i in range(len(mm) - 40)))
        firsts.append(mm[0] if mm else None)
        lasts.append(mm[-1] if mm else None)
        if want_rc:
            rc = sorted(m for m, _p in minimizers(revcomp(mate), db.opts) if m is not None)
            rc_ok &= int(rc == sorted(mm))
    self_rc = int(all(m == revcomp(m) for m in seqs))
    same = int(len(seqs) == 2 and lasts[0] is not None and firsts[1] is not None and lasts[0] == firsts[1])
    return {"ambig_indep": ambig, "repeats_indep": repeats, "ambig_repeat": a_rep, "ambig_new": a_new,
            "border_same": same, "minimizer_dup": dup, "distinct_min": len(seen), "first_last_same": fl_same, "recur40": rec40,
            "rc_invariant": rc_ok, "self_rc": self_rc}


def nspan_search(db, g: bytes, want_repeat: bool, start: int = 0) -> bytes:
    """A sequence with ONE N span whose first non-ambiguous k-mer afterwards is a REPEAT of the minimizer before
    the span (want_repeat) or a new minimizer (a LOOKUP or SKIP), found by search from `start` over the genome
    `g`. The scanner does not depend on the database, so the property holds on every database; which l-mer of the
    window is the minimum matters (the k-mer that starts at the N takes its minimum over the last four l-mers only,
    arch.md 3.7), hence the search."""
    n = len(g)
    for off in range(0, n):
        s = (start + off) % max(1, n - 380)
        w = g[s:s + 35]
        if want_repeat:
            unit = w + g[s + 100:s + 120] + w
            seq = unit + b"N" + unit
        else:
            seq = g[s:s + 80] + b"N" + g[s + 300:s + 380]
        tf = token_facts(db, [seq])
        if (want_repeat and tf["ambig_repeat"] >= 1) or (not want_repeat and tf["ambig_new"] >= 1
                                                         and tf["ambig_repeat"] == 0):
            return seq
    raise GenerationError(f"no N-span sequence (repeat={want_repeat}) in a genome of {n} bases")


def minimizer_list(db, seqs: list[bytes]) -> list[int]:
    return [m for mate in seqs for m, _p in minimizers(mate, db.opts) if m is not None]


def check_expect(spec, db, res, bundle, seqs: list[bytes] | None = None) -> None:
    f = facts(db, res)
    if seqs is not None:
        tf = token_facts(db, seqs, want_rc="rc_invariant" in spec.expect)
        f.update(tf)
        for model, indep in (("ambig", "ambig_indep"), ("repeats", "repeats_indep")):
            if f[model] != f[indep]:  # every case: the model's token counts equal the independent counts
                raise GenerationError(f"case {spec.id}: the model counts {model} = {f[model]} but the scanner "
                                      f"and the bytes give {f[indep]}")
    for key, want in spec.expect.items():
        if key not in f:
            raise GenerationError(f"case {spec.id}: unknown fact {key!r}")
        if not pred_ok(f, {key: want}):
            raise GenerationError(f"case {spec.id}: intended property {key} {want} does not hold "
                                  f"(model: {key} = {f[key]}); note: {spec.note}")
    for a, op, b in getattr(spec, "expect_counts", []):  # per-taxon tallies, by ordinal
        if bundle is None:
            raise GenerationError(f"case {spec.id}: expect_counts needs a synthetic bundle")
        ca = res.hit_counts.get(bundle.internal(resolve_ord(bundle, a)), 0)
        cb = res.hit_counts.get(bundle.internal(resolve_ord(bundle, b)), 0)
        if not OPS[op](ca, cb):
            raise GenerationError(f"case {spec.id}: count of {a} ({ca}) {op} count of {b} ({cb}) does not hold")
    ec = spec.expect_call
    if ec is not None:
        tax = db.taxonomy
        if ec[0] == "unclassified":
            want = 0
        else:
            if bundle is None:
                raise GenerationError(f"case {spec.id}: expect_call needs a synthetic bundle")
            ords = [bundle.internal(resolve_ord(bundle, o)) for o in ec[1:]]
            want = ords[0]
            for o in ords[1:]:
                want = tax.lca(want, o)
        if res.oracle_call != want:
            raise GenerationError(f"case {spec.id}: the call should be internal taxon {want} ({ec}) but the model "
                                  f"calls {res.oracle_call}; note: {spec.note}")


def check_relation(kind: str, spec, db, seqs, res, oseqs, ores) -> None:
    """Cross-case properties (spec.relate = (other id, kind))."""
    def bad(why):
        raise GenerationError(f"case {spec.id}: relation {kind} to {spec.relate[0]} fails: {why}")
    if kind == "revcomp_equal":
        if [revcomp(m) for m in seqs] != oseqs:
            bad("the other read is not the reverse complement")
        if res.oracle_call != ores.oracle_call or res.hit_counts != ores.hit_counts:
            bad(f"calls {res.oracle_call} / {ores.oracle_call}, tallies {res.hit_counts} / {ores.hit_counts}")
        if sorted(minimizer_list(db, seqs)) != sorted(minimizer_list(db, oseqs)):
            bad("the minimizer multisets differ")
    elif kind == "same_minimizers":
        if set(minimizer_list(db, seqs)) != set(minimizer_list(db, oseqs)):
            bad("the sets of minimizers differ")
    elif kind == "same_taxa":
        if res.taxa != ores.taxa or res.oracle_call != ores.oracle_call:
            bad("the taxon streams differ")
    else:
        raise ValueError(kind)


def resolve_ord(bundle, o) -> int:
    """An ordinal: an int, 'leafK' (the K-th leaf in tree order), 'farA' / 'farB' (the two leaves whose lowest
    common ancestor is shallowest; first such pair in tree order)."""
    if isinstance(o, int):
        return o
    if o.startswith("parent:"):  # the genome's taxon is the parent of another's
        inner = resolve_ord(bundle, int(o[7:]) if o[7:].isdigit() else o[7:])
        pt = int(bundle.db.taxonomy.parent[bundle.internal(inner)])
        for i in range(len(bundle.genomes)):
            if bundle.internal(i) == pt:
                return i
        raise ValueError(f"{o}: the parent is not a taxon with a genome")
    tax = bundle.db.taxonomy
    n = len(bundle.genomes)
    ints = [bundle.internal(i) for i in range(n)]
    parents = {int(tax.parent[t]) for t in ints}
    leaves = [i for i in range(n) if ints[i] not in parents]
    m = re.fullmatch(r"leaf(\d+)", o)
    if m:
        return leaves[int(m.group(1))]
    if o in ("farA", "farB"):
        depth = classify.taxon_depths(tax)
        best = None
        for a in range(len(leaves)):
            for b in range(a + 1, len(leaves)):
                d = int(depth[tax.lca(ints[leaves[a]], ints[leaves[b]])])
                if best is None or d < best[0]:
                    best = (d, leaves[a], leaves[b])
        return best[1] if o == "farA" else best[2]
    raise ValueError(f"bad ordinal {o!r}")


# ------------------------------------------------------------------------------ recipes (edge-case data)

class Recipes:
    """Evaluates the sequence recipes of the hand-specified cases against one synthetic bundle. A recipe is a
    str (literal), or a list ``[op, ...]``:
      ["g", ord, start, length]        genome slice          ["rc", r]  reverse complement   ["pal", r]  r + rc(r)
      ["cat", r...]  ["catN", n, r...] concatenation, the latter with n N between pieces
      ["rep", r, n]  ["lower", r]  ["at", r, pos, ch] (replace one character; negative pos from the end)
      ["cut", r, start, length]  ["rnd", seed, n] random ACGT  ["Ns", n]
      ["spec", ord, n, which]          a 35..: window of the genome of `ord` whose k-mers all hit that very taxon
                                       and whose hit tally is n (the which-th such window)
      ["win", ord, where, which, lens] the which-th window of the genome `ord` ('any' = first genome with one)
                                       whose model facts satisfy `where` (lens: window lengths tried)
      ["skipwin", n]                   (capped database) a window of >= n bases whose minimizers are all skipped
      ["mixwin", n]                    (capped database) a window of n bases with a skipped and a looked-up one
      ["longest", mult]                a genome slice of mult x the longest real read length (ctx.longest)
    Searches use the model (batch path), so the intended property is constructed from the database."""

    def __init__(self, bundle, longest: int = 151):
        self.b = bundle
        self.longest = longest
        self._win = {}

    def _windows(self, ordinal: int, lens: tuple) -> list:
        key = (ordinal, lens)
        if key not in self._win:
            g = self.b.genomes[ordinal][1]
            wins = [(s, L) for L in lens for s in range(0, len(g) - L + 1)]
            frags = [[reads.Record("w", g[s:s + L])] for s, L in wins]
            out = batch.classify_batch(self.b.db, frags, Params(t_max=T_MAX), want_results=True)
            self._win[key] = [(s, L, facts(self.b.db, r), r) for (s, L), r in zip(wins, out.results)]
        return self._win[key]

    def _find(self, ordinal, where, which, lens, only=None):
        ords = range(len(self.b.genomes)) if ordinal == "any" else [resolve_ord(self.b, ordinal)]
        n = which
        for o in ords:
            for s, L, f, r in self._windows(o, tuple(lens)):
                if only is not None and (set(r.hit_counts) != {self.b.internal(o)}):
                    continue
                if pred_ok(f, where):
                    if n == 0:
                        return self.b.genomes[o][1][s:s + L]
                    n -= 1
        raise GenerationError(f"no window for {where} (ordinal {ordinal}, which {which}) in database "
                              f"{self.b.name}")

    def _cands(self, ordinal, k: int = 8) -> list[bytes]:
        """Up to k windows (35..40 bases) of the genome of `ordinal` whose k-mers all hit exactly that taxon,
        spread over the genome."""
        o = resolve_ord(self.b, ordinal)
        t = self.b.internal(o)
        g = self.b.genomes[o][1]
        seen, out = set(), []
        for s, L, f, r in self._windows(o, tuple(range(35, 41))):
            if set(r.hit_counts) == {t} and f["hit_groups"] >= 1:
                w = g[s:s + L]
                if w not in seen:
                    seen.add(w)
                    out.append(w)
        if not out:
            raise GenerationError(f"database {self.b.name}: no window of ordinal {ordinal} hits only its own taxon")
        step = max(1, len(out) // k)
        return out[::step][:k]

    def chain(self, opts: dict, ords: list) -> bytes:
        """Windows of the given genomes (repeats allowed: other windows) joined by one N, found by depth-first
        search so that the whole read's tally holds exactly the taxa of `ords` (the k-mer that starts at an N
        is not ambiguous, so each junction can add a hit), and `opts`: equal (all counts equal), where (facts)."""
        ordl = [resolve_ord(self.b, o) for o in ords]
        cand = {o: self._cands(o) for o in set(ordl)}
        params = Params(t_max=T_MAX)

        def dfs(i, cur, used):
            if i == len(ordl):
                res = classify_fragment(self.b.db, [cur], params)
                if opts.get("equal") and len(set(res.hit_counts.values())) != 1:
                    return None
                return cur if pred_ok(facts(self.b.db, res), opts.get("where", {})) else None
            for c in cand[ordl[i]]:
                if c in used:
                    continue
                nxt = cur + b"N" + c if cur else c
                res = classify_fragment(self.b.db, [nxt], params)
                if set(res.hit_counts) != {self.b.internal(x) for x in ordl[:i + 1]}:
                    continue
                out = dfs(i + 1, nxt, used | {c})
                if out is not None:
                    return out
            return None

        out = dfs(0, b"", frozenset())
        if out is None:
            raise GenerationError(f"database {self.b.name}: no chain of windows for {ords} with {opts}")
        return out

    def seq(self, r) -> bytes:
        if isinstance(r, str):
            return r.encode()
        op, *a = r
        if op == "g":
            o, s, L = a
            return self.b.genomes[resolve_ord(self.b, o)][1][s:s + L]
        if op == "cat":
            return b"".join(self.seq(x) for x in a)
        if op == "catN":
            return (b"N" * a[0]).join(self.seq(x) for x in a[1:])
        if op == "rc":
            return revcomp(self.seq(a[0]))
        if op == "pal":
            s = self.seq(a[0])
            return s + revcomp(s)
        if op == "rep":
            return self.seq(a[0]) * a[1]
        if op == "lower":
            return self.seq(a[0]).lower()
        if op == "at":
            s = bytearray(self.seq(a[0]))
            s[a[1]] = ord(a[2])
            return bytes(s)
        if op == "cut":
            return self.seq(a[0])[a[1]:a[1] + a[2]]
        if op == "rnd":
            rng = np.random.default_rng([a[0], 7])
            return BASES[rng.integers(0, 4, size=a[1])].tobytes()
        if op == "Ns":
            return b"N" * a[0]
        if op == "nspan":
            return nspan_search(self.b.db, self.b.genomes[resolve_ord(self.b, a[0])][1], a[1] == "repeat")
        if op == "chain":
            return self.chain(a[0], a[1:])
        if op == "spec":
            o, n, which = a
            return self._find(o, {"kmers_hit": f"=={n}", "hit_groups": f"=={n}"} if n == 1 else
                              {"kmers_hit": f"=={n}"}, which, (35,) if n == 1 else (35 + n - 1,), only=True)
        if op == "win":
            o, where, which, lens = a
            return self._find(o, where, which, lens)
        if op == "skipwin":
            n = a[0]
            return self._find("any", {"lookups": "==0", "skipped": ">=1"}, 0, (n,))
        if op == "mixwin":
            return self._find("any", {"lookups": ">=1", "skipped": ">=1", "hit_groups": ">=1"}, 0, (a[0],))
        if op == "longest":
            L = self.longest * a[0]
            g = self.b.genomes[0][1]
            if len(g) < L:
                raise GenerationError(f"root genome ({len(g)} bases) is shorter than {L}")
            return g[:L]
        raise ValueError(f"unknown recipe op {op!r}")


def edge_rows(longest: int) -> list[dict]:
    """Hand-specified cases: id, db, mates (recipes), focus (Review Focus items), what it exercises (note), and
    the facts that must hold (expect: model and scanner facts; expect_call; expect_counts; relate to another
    row; printed_id = the id column of the oracle line). Every row asserts the property its name states."""
    T, C = "tiny", "capped"
    W35 = lambda o, w=0: ["spec", o, 1, w]  # noqa: E731  one k-mer that hits exactly taxon `o`
    L2 = 2 * longest
    g = lambda o, s, n: ["g", o, s, n]  # noqa: E731
    rows = [
        # --- Review Focus 1: reads with no (or exactly one) complete k-mer
        dict(id="empty_read", db=T, mates=[""], focus=[1], note="empty sequence: the oracle still prints a line (len 0, 0:0)", expect={"kmers": "==0", "lookups": "==0", "ambig": "==0"}),
        dict(id="one_base", db=T, mates=["A"], focus=[1], note="1 base, shorter than l", expect={"kmers": "==0"}),
        dict(id="shorter_than_l", db=T, mates=[g(0, 0, 30)], focus=[1], note="30 bases < l = 31", expect={"kmers": "==0"}),
        dict(id="k_minus_1", db=T, mates=[g(0, 100, 34)], focus=[1], note="k - 1 = 34 clean bases: no k-mer, line printed", expect={"kmers": "==0", "lookups": "==0"}),
        dict(id="exactly_k", db=T, mates=[g(0, 100, 35)], focus=[1], note="exactly k = 35 bases: one k-mer, one lookup", expect={"kmers": "==1", "lookups": "==1"}),
        dict(id="k_plus_1", db=T, mates=[g(0, 100, 36)], focus=[1], note="k + 1 bases: two k-mers", expect={"kmers": "==2"}),
        dict(id="all_n", db=T, mates=[["Ns", 100]], focus=[1], note="100 N: all 66 k-mers ambiguous", expect={"kmers": "==66", "ambig": "==66", "lookups": "==0"}),
        dict(id="no_clean_window", db=T, mates=[["rep", ["cat", g(0, 0, 29), "N"], 4]], focus=[1], note="N every 30th base: no run of k clean bases, every one of the 86 k-mers ambiguous", expect={"kmers": "==86", "ambig": "==86", "lookups": "==0", "hit_groups": "==0"}),
        dict(id="n_at_0", db=T, mates=[["cat", "N", g(0, 0, 80)]], focus=[1, 6], note="N as the first base: the k-mer that starts at it is not ambiguous (arch.md 3.7)", expect={"ambig": "==0", "kmers": "==47"}),
        dict(id="n_in_middle", db=T, mates=[["cat", g(1, 0, 60), "N", g(1, 61, 60)]], focus=[1, 6], note="one N in the middle: the 34 k-mers that have it among their last 34 bases", expect={"ambig": "==34", "kmers": "==87"}),
        dict(id="n_in_last_l_minus_1", db=T, mates=[["at", g(2, 0, 90), -10, "N"]], focus=[1, 6], note="N at index 80 of 90 (within the last l - 1 = 30 bases): the last 10 k-mers ambiguous", expect={"ambig": "==10", "kmers": "==56"}),
        dict(id="n_at_last", db=T, mates=[["cat", g(2, 0, 90), "N"]], focus=[1, 6], note="N as the last base: only the last k-mer ambiguous", expect={"ambig": "==1", "kmers": "==57"}),
        dict(id="two_n_closer_than_l", db=T, mates=[["at", ["at", g(3, 0, 120), 40, "N"], 50, "N"]], focus=[1, 6], note="two N 10 apart (< l): the two ambiguous ranges overlap, 44 k-mers", expect={"ambig": "==44", "kmers": "==86"}),
        dict(id="two_n_far_apart", db=T, mates=[["at", ["at", g(3, 0, 160), 30, "N"], 110, "N"]], focus=[1, 6], note="two N 80 apart: 30 + 34 ambiguous k-mers, clean k-mers between", expect={"ambig": "==64", "kmers": "==126", "lookups": ">=1"}),
        dict(id="upper_case_100", db=T, mates=[g(4, 0, 100)], focus=[6], note="the upper-case twin of lower_case and mixed_case", expect={"kmers": "==66"}),
        dict(id="lower_case", db=T, mates=[["lower", g(4, 0, 100)]], focus=[6], note="all lower case: the same taxon stream as its upper-case twin", expect={"kmers": "==66", "ambig": "==0"}, relate=["upper_case_100", "same_taxa"]),
        dict(id="mixed_case", db=T, mates=[["cat", ["lower", g(4, 0, 50)], g(4, 50, 50)]], focus=[6], note="half lower case: the same taxon stream as its upper-case twin", expect={"kmers": "==66", "ambig": "==0"}, relate=["upper_case_100", "same_taxa"]),
        dict(id="iupac_codes", db=T, mates=[["at", ["at", ["at", ["at", g(5, 0, 150), 20, "R"], 55, "Y"], 90, "K"], 120, "M"]], focus=[6], note="IUPAC two-base codes at 20, 55, 90, 120 are ambiguous like N: 114 of 116 k-mers", expect={"ambig": "==114", "kmers": "==116"}),
        dict(id="u_and_dash", db=T, mates=[["at", ["at", g(5, 0, 120), 30, "U"], 80, "-"]], focus=[6], note="U and - are not bases: 30 + 34 ambiguous k-mers", expect={"ambig": "==64", "kmers": "==86"}),
        dict(id="crlf_record", db=T, mates=[g(6, 0, 100)], focus=[6], note="CR LF line ends (the CR is dropped: the reader sees the plain sequence)", fmt=dict(eol=b"\r\n"), expect={"kmers": "==66", "ambig": "==0"}),
        dict(id="crlf_multiline", db=T, mates=[g(6, 0, 130)], focus=[6], note="CR LF on a record wrapped over 4 lines: every line's CR dropped", fmt=dict(eol=b"\r\n", wrap=40), expect={"kmers": "==96", "ambig": "==0"}),
        dict(id="lone_cr_first_line", db=T, mates=[["cat", "\r", g(6, 0, 80)]], focus=[6], note="a first non-empty sequence line that is just CR LF keeps one CR (arch.md 6): the sequence starts with a non-base, the k-mer starting at it is not ambiguous", fmt=dict(lone_cr=True), expect={"kmers": "==47", "ambig": "==0"}),
        dict(id="multiline_wrapped", db=T, mates=[g(6, 0, 130)], focus=[6], note="sequence wrapped over 4 lines of 40", fmt=dict(wrap=40), expect={"kmers": "==96", "ambig": "==0"}),
        dict(id="empty_lines_in_sequence", db=T, mates=[g(7, 0, 90)], focus=[6], note="blank lines between sequence lines are skipped", fmt=dict(wrap=30, blank_lines=True), expect={"kmers": "==56", "ambig": "==0"}),
        dict(id="header_with_comment", db=T, mates=[g(7, 0, 90)], focus=[6], note="id = header up to the first white space", ids=["header_with_comment some free text"], expect={"kmers": "==56"}),
        dict(id="header_with_tab", db=T, mates=[g(7, 0, 90)], focus=[6], note="a tab ends the id too", ids=["header_with_tab\tafter tab"], expect={"kmers": "==56"}),
        # --- Review Focus 3: reverse complement
        dict(id="revcomp_fwd", db=T, mates=[g(8, 0, 150)], focus=[3], note="a read ...", expect={"rc_invariant": "==1", "kmers": "==116"}),
        dict(id="revcomp_rev", db=T, mates=[["rc", g(8, 0, 150)]], focus=[3], note="... and its reverse complement: the same minimizer multiset, the same tally and call", expect={"rc_invariant": "==1", "kmers": "==116"}, relate=["revcomp_fwd", "revcomp_equal"]),
        dict(id="palindromic_read", db=T, mates=[["pal", g(9, 0, 60)]], focus=[3], note="a read equal to its own reverse complement (no palindromic l-mer exists for odd l = 31): the strands give one minimizer multiset", expect={"self_rc": "==1", "rc_invariant": "==1", "kmers": "==86"}),
        # --- Review Focus 4: capped index
        dict(id="capped_all_skipped", db=C, mates=[["skipwin", 60]], focus=[4], note="every minimizer below minimum_acceptable_hash: no lookup, skipped", expect={"lookups": "==0", "skipped": ">=1", "hit_groups": "==0"}, expect_call=["unclassified"]),
        dict(id="capped_mixed", db=C, mates=[["mixwin", 120]], focus=[4], note="some minimizers skipped, some looked up", expect={"lookups": ">=1", "skipped": ">=1"}),
        dict(id="capped_full_genome_read", db=C, mates=[g(0, 0, 300)], focus=[4], note="a long read of the root genome in the capped index", expect={"skipped": ">=1", "lookups": ">=1"}),
        dict(id="capped_multicell_probe", db=C, mates=[["win", "any", {"max_probe": ">=3", "lookups": ">=1"}, 0, [100]]], focus=[2, 4], note="capped index: a lookup that reads >= 3 cells (the capped table has runs of up to 5 occupied cells at load 0.11)", expect={"max_probe": ">=3", "lookups": ">=1"}),
        dict(id="capped_homopolymer", db=C, mates=[["rep", "A", 100]], focus=[4, 7], note="poly-A: minimizer 0, hash 0 < minimum_acceptable_hash: skipped once, the 65 repeats carry taxon 0", expect={"skipped": "==1", "lookups": "==0", "repeats": "==65", "kmers_hit": "==0"}),
        # --- Review Focus 7 (single end): the repeated-minimizer shortcut
        dict(id="homopolymer_A", db=T, mates=[["rep", "A", 100]], focus=[7], note="one minimizer for every k-mer: one lookup, 65 repeats", expect={"lookups": "==1", "repeats": "==65"}),
        dict(id="homopolymer_T", db=T, mates=[["rep", "T", 100]], focus=[3, 7], note="poly-T has poly-A's canonical l-mer: the same minimizer as homopolymer_A", expect={"lookups": "==1", "repeats": "==65"}, relate=["homopolymer_A", "same_minimizers"]),
        dict(id="homopolymer_A_then_T", db=T, mates=[["cat", ["rep", "A", 60], ["rep", "T", 60]]], focus=[3, 7], note="poly-A then poly-T: the first k-mer (all A) and the last (all T) have the SAME minimizer (poly-T canonicalises to poly-A); only the junction k-mers add others (A60 + C60 fails first_last_same). distinct_min <= 8 is empirical: observed 6 on tiny (A60+C60 observed 15)", expect={"first_last_same": "==1", "distinct_min": "<=8", "repeats": ">=50"}),
        dict(id="dinucleotide_repeat", db=T, mates=[["rep", "AC", 60]], focus=[7], note="period-2 repeat: at most 2 distinct minimizers in the whole read (derived: a period-2 sequence has two l-mer phases; observed 1 because the canonical forms coincide)", expect={"distinct_min": "<=2", "repeats": ">=80"}),
        dict(id="trinucleotide_repeat", db=T, mates=[["rep", "ACG", 40]], focus=[7], note="period-3 low-complexity repeat: at most 3 distinct minimizers (derived: three l-mer phases; observed 1)", expect={"distinct_min": "<=3", "repeats": ">=80"}),
        dict(id="tandem_genome_unit", db=T, mates=[["rep", g(10, 0, 40), 4]], focus=[7], note="a 40-base genome unit repeated 4 times: minimizers recur every period (recur40, derived); distinct_min <= 20 is empirical: observed 13 on tiny, a random 160-base read has 42", expect={"recur40": "==1", "distinct_min": "<=20", "minimizer_dup": ">=60"}),
        dict(id="repeat_across_n", db=T, mates=[["nspan", 11, "repeat"]], focus=[6, 7], note="the same minimizer before and after an N span: the first k-mer after the span is a REPEAT of the one before it (searched)", expect={"ambig_repeat": ">=1", "ambig": ">=1"}),
        dict(id="lookup_after_n", db=T, mates=[["nspan", 11, "new"]], focus=[6, 7], note="complement of repeat_across_n: the first k-mer after the span has a new minimizer (a lookup, not a repeat)", expect={"ambig_new": ">=1", "ambig_repeat": "==0"}),
        dict(id="poly_A_N_poly_A", db=T, mates=[["cat", ["rep", "A", 50], "N", ["rep", "A", 50]]], focus=[6, 7], note="poly-A, one N, poly-A: the first k-mer after the span is a REPEAT of the poly-A minimizer", expect={"ambig_repeat": "==1", "lookups": "==1"}),
        # --- Review Focus 5: the vote
        dict(id="hit_groups_exactly_1", db=T, mates=[W35(0)], focus=[5], note="one lookup hit, one hit group: voided by --minimum-hit-groups 2", expect={"hit_groups": "==1", "vote": "!=0", "classified": "==0"}, expect_call=["unclassified"]),
        dict(id="hit_groups_exactly_2", db=T, mates=[["chain", {"where": {"hit_groups": "==2"}}, 0, 0]], focus=[5], note="exactly two hit groups, both on the root: classified (the boundary of --minimum-hit-groups 2)", expect={"hit_groups": "==2", "classified": "==1"}, expect_call=["ord", 0]),
        dict(id="one_group_many_kmers", db=T, mates=[["win", "any", {"hit_groups": "==1", "kmers_hit": ">=3", "vote": "!=0"}, 0, list(range(36, 46))]], focus=[5], note="one hit group carrying >= 3 k-mers is still voided", expect={"hit_groups": "==1", "kmers_hit": ">=3", "classified": "==0"}, expect_call=["unclassified"]),
        dict(id="tie_two_leaves_lca", db=T, mates=[["chain", {"equal": True, "where": {"hit_groups": ">=2"}}, "leaf0", "leaf1"]], focus=[5], note="two leaves with equal tallies: equal path scores, the call is their lowest common ancestor", expect={"distinct": "==2"}, expect_call=["lca", "leaf0", "leaf1"]),
        dict(id="tie_three_way_lca", db=T, mates=[["chain", {"equal": True, "where": {"hit_groups": ">=2"}}, "leaf0", "leaf1", "leaf2"]], focus=[5], note="three leaves with equal tallies: LCA of all three", expect={"distinct": "==3"}, expect_call=["lca", "leaf0", "leaf1", "leaf2"]),
        dict(id="tie_far_leaves_lca", db=T, mates=[["chain", {"equal": True, "where": {"hit_groups": ">=2"}}, "farA", "farB"]], focus=[5], note="two leaves with equal tallies whose lowest common ancestor is shallowest", expect={"distinct": "==2"}, expect_call=["lca", "farA", "farB"]),
        dict(id="call_at_root", db=T, mates=[["chain", {"where": {"hit_groups": ">=2"}}, 0, 0, 0]], focus=[5], note="k-mers whose minimizers belong to the root genome: classified at the root", expect={"classified": "==1", "distinct": "==1"}, expect_call=["ord", 0]),
        dict(id="path_score_beats_count", db=T, mates=[["chain", {"where": {"hit_groups": ">=2"}}, "parent:leaf0", "parent:leaf0", "parent:leaf0", "leaf0"]], focus=[5], note="the parent of leaf0 has MORE k-mer hits than leaf0, yet leaf0 is called: its root-to-leaf path score (own + parent's hits) is the maximum", expect={"distinct": "==2"}, expect_call=["ord", "leaf0"], expect_counts=[["parent:leaf0", ">", "leaf0"]]),
        dict(id="distinct_8_not_escalated", db=T, mates=[["chain", {}] + list(range(8))], focus=[5], note="exactly T_MAX = 8 distinct taxa: not escalated", expect={"distinct": "==8", "escalate": "==0"}),
        dict(id="distinct_9_escalated", db=T, mates=[["chain", {}] + list(range(9))], focus=[5], note="9 distinct taxa > T_MAX: ESCALATE, no call (the oracle line still carries the unbounded call)", expect={"distinct": "==9", "escalate": "==1"}),
        dict(id="distinct_12_escalated", db=T, mates=[["chain", {}] + list(range(12))], focus=[5], note="12 distinct taxa: escalated", expect={"distinct": "==12", "escalate": "==1"}),
        dict(id="very_long_read", db=T, mates=[["longest", 2]], focus=[1], note="one read of 2 x the longest read length of the real sets", expect={"kmers": f"=={L2 - 34}"}),
        # --- paired: Review Focus 7 and the empty / short mates
        dict(id="pe_empty_mate1", db=T, mates=["", g(0, 0, 100)], focus=[1, 7], note="paired, mate 1 empty: taxa = [MATE, ...]", expect={"border": "==1", "kmers": "==66"}, ids=["pe_empty_mate1/1", "pe_empty_mate1/2"], printed_id="pe_empty_mate1"),
        dict(id="pe_empty_mate2", db=T, mates=[g(0, 0, 100), ""], focus=[1, 7], note="paired, mate 2 empty", expect={"border": "==1", "kmers": "==66"}),
        dict(id="pe_both_empty", db=T, mates=["", ""], focus=[1, 7], note="two empty mates: the hit list is the border alone", expect={"kmers": "==0", "border": "==1"}),
        dict(id="pe_mate_shorter_than_k", db=T, mates=[g(1, 0, 20), g(1, 200, 100)], focus=[1, 7], note="mate 1 shorter than k: no k-mer, then the border", expect={"border": "==1", "kmers": "==66"}),
        dict(id="pe_both_shorter_than_k", db=T, mates=[g(1, 0, 20), g(1, 200, 30)], focus=[1, 7], note="both mates shorter than k", expect={"border": "==1", "kmers": "==0"}),
        dict(id="pe_ids_slash12", db=T, mates=[g(2, 0, 100), ["rc", g(2, 150, 100)]], focus=[7], note="ids ending /1 and /2: the trailing /1 is removed from the printed id", ids=["frag7/1", "frag7/2"], printed_id="frag7"),
        dict(id="pe_id_no_suffix", db=T, mates=[g(2, 0, 100), ["rc", g(2, 150, 100)]], focus=[7], note="ids without a mate suffix", ids=["frag8", "frag8"], printed_id="frag8"),
        dict(id="pe_id_short_slash1", db=T, mates=[g(2, 0, 80), g(2, 100, 80)], focus=[7], note="an id of length 2 ('/1') is not trimmed (TrimPairInfo needs > 2)", ids=["/1", "/2"], printed_id="/1"),
        dict(id="pe_id_len3_slash", db=T, mates=[g(2, 0, 80), g(2, 100, 80)], focus=[7], note="a 3-character id a/1 is trimmed to a", ids=["a/1", "a/2"], printed_id="a"),
        dict(id="pe_id_slash3", db=T, mates=[g(2, 0, 80), g(2, 100, 80)], focus=[7], note="/3 is not a mate suffix", ids=["frag/3", "frag/4"], printed_id="frag/3"),
        dict(id="pe_same_minimizer_across_border", db=T, mates=[["cat", g(3, 0, 60), g(3, 200, 35)], ["cat", g(3, 200, 35), g(3, 300, 60)]], focus=[7], note="mate 1's last k-mer is mate 2's first: the same minimizer on both sides of the border, but the cache restarts there (the model's repeat count equals the per-mate count)", expect={"border": "==1", "border_same": "==1"}),
        dict(id="pe_n_both_mates", db=T, mates=[["at", g(4, 0, 100), 50, "N"], ["at", g(4, 150, 100), 20, "N"]], focus=[6, 7], note="an N in each mate: 34 + 20 ambiguous k-mers", expect={"ambig": "==54", "kmers": "==132"}),
        dict(id="pe_mate2_all_n", db=T, mates=[g(4, 0, 100), ["Ns", 80]], focus=[1, 6, 7], note="mate 2 all N: its 46 k-mers ambiguous", expect={"ambig": "==46", "kmers": "==112", "border": "==1"}),
        dict(id="pe_homopolymer_mates", db=T, mates=[["rep", "A", 80], ["rep", "T", 80]], focus=[3, 7], note="poly-A mate, poly-T mate: the same canonical minimizer on both sides of the border, and the second mate's first k-mer is a LOOKUP again (the cache restarts). That last_taxon is not reset at the border cannot be observed: the first clean k-mer of a mate is always a lookup or skip (arch.md 6)", expect={"border": "==1", "border_same": "==1", "lookups": "==2"}),
        dict(id="pe_capped_mates", db=C, mates=[["mixwin", 100], ["rc", ["mixwin", 100]]], focus=[4, 7], note="paired against the capped index", expect={"skipped": ">=1", "border": "==1"}),
    ]
    for r in rows:
        r["paired"] = r["id"].startswith("pe_")
        if r["paired"] and len(r["mates"]) != 2:
            raise AssertionError(r["id"])
        if not (r.get("expect") or r.get("expect_call") or r.get("printed_id")):
            raise AssertionError(f"edge row {r['id']} asserts nothing")
    return rows

