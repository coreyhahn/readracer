// SPDX-License-Identifier: Apache-2.0
// tb_km_scan: km_scan + km_events (docs/rtl.md §5.1-§5.3, §9.2; Gate 1 Task 7) against
//   - the stage files of the five committed sets (Task 2, ref/dump_stages.py): tb/gen/<set>/stages/scan.txt (every
//     k-mer item: ambiguous or not, and the minimizer of a clean one) and stages/events.txt (every event, all fields),
//     with the symbols parsed here from tb/gen/<set>/cases.txt (frag_hex, arch.md §10.1);
//   - 10^5 seeded random fragments (ref/gen_scan_tests.py, +rand=<dir>): rand_in.txt, rand_events.txt (every
//     fragment) and rand_scan.txt (the items of the first +nscan fragments).
// The testbench is km_lbuf: it drives sym_beat_t beats itself. Three passes:
//   0  committed sets, the canonical km_lbuf packing (greedy 4 symbols per beat, the 5 alone, frag_end on the last
//      beat), in_valid whenever a beat is ready and both event outputs always ready: measures the throughput
//      (symbols and beats per cycle) and the latency (frag_end beat accepted -> scan link, -> FEND popped);
//   1  committed sets again, 2 random packing and back-pressure: beats of 1-4 symbols, rare empty beats, frag_end
//      sometimes on a separate empty beat, garbage in sym[i >= nvalid], in_valid gaps and random out_ready[1:0]
//      (10 and 01 included) in phases of 1,000 cycles. Pass 2 is the random set, which also holds MALFORMED and
//      OVERSIZE fragments, some presented with garbage symbol beats (the scanner must ignore them: only FEND(0, fl)).
// Checks: every item on the internal scan -> events link (item, amb, and mm of a clean item) and every event popped
// from km_events (kind, pos, mm, fl exactly) in order; per-set case counts (240, 70, 30, 62, 300) and the random
// count; no output without an expected value; a watchdog. Drive and sample at negedge only (the lab's working rules).

`default_nettype none

module tb_km_scan;
    import km_pkg::*;

    localparam longint CYC_LIMIT = 600_000_000;
    localparam int     QMAX      = 256;         // beats the reader may run ahead
    localparam int     EV_DEPTH  = 64;
    localparam int     STALL_MAX = 20_000;

    logic clk = 1'b0;
    initial forever #2 clk = ~clk;

    logic         rst_n;
    logic         in_valid, in_ready;
    sym_beat_t    in_beat;
    logic         sc_valid, sc_ready;
    scan_out_t    sc;
    logic [1:0]   ev_valid, ev_ready;
    event_t [1:0] ev;

    km_scan u_scan (
        .clk, .rst_n, .in_valid, .in_ready, .in_beat, .out_valid(sc_valid), .out_ready(sc_ready), .out_scan(sc));
    km_events #(.DEPTH(EV_DEPTH)) u_events (
        .clk, .rst_n, .in_valid(sc_valid), .in_ready(sc_ready), .in_scan(sc),
        .out_valid(ev_valid), .out_ready(ev_ready), .out_ev(ev));

    function automatic logic [63:0] xs64(input logic [63:0] x);
        logic [63:0] y;
        y = x ^ (x << 13);
        y = y ^ (y >> 7);
        return y ^ (y << 17);
    endfunction

    // ------------------------------------------------------------------------------------ shared state
    typedef struct packed {
        logic        fend;    // the fragment's end: no item expected before it any more
        logic        skip;    // the fragment's items are not checked (random fragments past +nscan)
        logic        amb;
        logic [61:0] mm;
    } xitem_t;

    sym_beat_t bq   [$];          // beats to drive
    xitem_t    xq   [$];          // expected items on the scan link
    event_t    xe   [$];          // expected events
    string     xid  [$];          // fragment ids, popped with FEND
    longint    fe_t [$];          // cycle the fragment's frag_end beat was accepted (FEND latency)
    longint    fs_t [$];          // the same (scan link latency)
    int        fsyms[$];          // the symbols of the fragment being read
    int        mode = 0;          // 0 canonical full rate, 1 random
    int        pass = 0;
    bit        rst_done = 1'b0, gen_done = 1'b0;
    logic [63:0] rng_g = 64'h243f6a8885a308d3;
    longint    cyc = 0;

    // pending rows of the expected files being read
    string       ps_id, pe_id;
    logic [3:0]  ps_mate, ps_amb, pe_kind, pe_fl;
    logic [23:0] ps_pos, pe_pos;
    logic [63:0] ps_mm, pe_mm;
    bit          ps_ok, pe_ok;

    // statistics
    int     n_set [5];
    int     n_rand = 0, n_ev = 0, n_items = 0, n_skip_frag = 0, n_kind [5];
    longint p0_first = -1, p0_last = 0, p0_beats = 0, p0_syms = 0, p0_stall = 0;
    longint beats_all = 0, syms_all = 0;
    int     lat_sc_min = 1 << 30, lat_sc_max = 0, lat_ev_min = 1 << 30, lat_ev_max = 0;

    // --------------------------------------------------------------------------------------- reading
    function automatic int hexd(input byte c);
        if (c >= "0" && c <= "9") return int'(c) - 48;
        if (c >= "a" && c <= "f") return int'(c) - 87;
        if (c >= "A" && c <= "F") return int'(c) - 55;
        $fatal(1, "tb_km_scan: bad hex digit '%c'", c);
        return 0;
    endfunction

    function automatic bit read_srow(input int fd);
        int r;
        r = $fscanf(fd, "%s %h %h %h %h", ps_id, ps_mate, ps_pos, ps_amb, ps_mm);
        if (r == 5) begin
            if (ps_mate > 4'd1 || ps_amb > 4'd1 || ps_mm[63:62] != 2'b00 || (ps_amb[0] && ps_mm != '0))
                $fatal(1, "tb_km_scan: scan row of %s out of range", ps_id);
            return 1'b1;
        end
        if (!$feof(fd)) $fatal(1, "tb_km_scan: unreadable scan row after %s", ps_id);
        return 1'b0;
    endfunction

    function automatic bit read_erow(input int fd);
        int r;
        r = $fscanf(fd, "%s %h %h %h %h", pe_id, pe_kind, pe_pos, pe_mm, pe_fl);
        if (r == 5) begin
            if (pe_kind > 4'd4 || pe_mm[63:62] != 2'b00 || pe_fl > 4'd7)
                $fatal(1, "tb_km_scan: event row of %s out of range", pe_id);
            return 1'b1;
        end
        if (!$feof(fd)) $fatal(1, "tb_km_scan: unreadable event row after %s", pe_id);
        return 1'b0;
    endfunction

    // expected items and events of fragment id (rows of the pending files with that id); chk 0: items not checked
    function automatic void push_expected(input string id, input bit chk, input int fs, input int fe);
        event_t e;
        xitem_t x;
        int     p;
        xid.push_back(id);
        p = 0;
        while (ps_ok && ps_id == id) begin
            if (int'(ps_pos) != p) $fatal(1, "tb_km_scan: %s: scan row pos %0d, expected %0d", id, ps_pos, p);
            p++;
            if (!chk) $fatal(1, "tb_km_scan: scan rows for %s, which is past +nscan", id);
            x = '{fend: 1'b0, skip: 1'b0, amb: ps_amb[0], mm: ps_mm[61:0]};
            xq.push_back(x);
            ps_ok = read_srow(fs);
        end
        x = '{fend: chk, skip: !chk, amb: 1'b0, mm: '0};
        xq.push_back(x);
        if (!(pe_ok && pe_id == id)) $fatal(1, "tb_km_scan: no event row for %s", id);
        while (pe_ok && pe_id == id) begin
            e.kind = ev_kind_e'(pe_kind[2:0]);
            e.pos  = pe_pos;
            e.mm   = pe_mm[61:0];
            e.fl   = pe_fl[2:0];
            xe.push_back(e);
            pe_ok = read_erow(fe);
        end
    endfunction

    task automatic push_beat(input sym_beat_t b);
        int k;
        k = 0;
        while (bq.size() >= QMAX) begin
            @(negedge clk);
            k++;
            if (k > STALL_MAX) $fatal(1, "tb_km_scan: beat queue stalled for %0d cycles", k);
        end
        bq.push_back(b);
    endtask

    function automatic int rnd(input int m);
        rng_g = xs64(rng_g);
        return int'(rng_g[31:0] % 32'(m));
    endfunction

    // beats of one fragment from fsyms (the km_lbuf protocol, docs/rtl.md §2.2), canonical in mode 0
    task automatic build_frag(input frag_flags_t fl, input int n, input bit drive);
        sym_beat_t b, e;
        int        k, lim, ns;
        bit        skip, last, fend;
        skip = fl.malformed || fl.oversize;
        ns   = fsyms.size();
        if (n < 0 || n >= (1 << CNT_W)) $fatal(1, "tb_km_scan: n %0d out of range", n);
        e = '0;
        e.desc.n  = n[CNT_W-1:0];
        e.desc.fl = fl;
        if (ns == 0 || (skip && !drive)) begin
            e.frag_end = 1'b1;
            push_beat(e);
            return;
        end
        b   = e;
        k   = 0;
        lim = (mode == 0 || rnd(100) < 80) ? 4 : 1 + rnd(3);
        for (int j = 0; j < ns; j++) begin
            last = (j == ns - 1);
            if (fsyms[j] == 5 && !skip) begin
                if (k > 0) begin
                    b.nvalid = 3'(k);
                    push_beat(b);
                    b = e;
                    k = 0;
                    lim = (mode == 0 || rnd(100) < 80) ? 4 : 1 + rnd(3);
                end
                b.mate_bdry = 1'b1;
                fend = last && (mode == 0 || rnd(100) < 75);
                b.frag_end = fend;
                if (mode != 0) b.sym = 16'(rnd(65536));                 // ignored on the boundary beat
                push_beat(b);
                b = e;
                if (last && !fend) begin
                    b.frag_end = 1'b1;
                    push_beat(b);
                end
                continue;
            end
            if (k == 0 && mode != 0) b.sym = 16'(rnd(65536));          // garbage beyond nvalid
            b.sym[k] = 4'(fsyms[j]);
            k++;
            if (k == lim || last) begin
                fend = last && (mode == 0 || rnd(100) < 75);
                b.nvalid    = 3'(k);
                b.frag_end  = fend;
                if (skip && rnd(100) < 20) b.mate_bdry = 1'b1;           // garbage of a MALFORMED fragment
                push_beat(b);
                b = e;
                k = 0;
                lim = (mode == 0 || rnd(100) < 80) ? 4 : 1 + rnd(3);
                if (last && !fend) begin
                    b.frag_end = 1'b1;
                    push_beat(b);
                end else if (!last && mode != 0 && rnd(100) < 1) begin
                    push_beat(b);                                        // an empty beat inside the fragment
                end
            end
        end
    endtask

    function automatic void open_set(input string scan_f, input string ev_f, output int fs, output int fe);
        string line;
        int    r;
        fs = $fopen(scan_f, "r");
        fe = $fopen(ev_f, "r");
        if (fs == 0) $fatal(1, "tb_km_scan: cannot open %s", scan_f);
        if (fe == 0) $fatal(1, "tb_km_scan: cannot open %s", ev_f);
        r = $fgets(line, fs);
        if (r == 0 || line.substr(0, 1) != "# ") $fatal(1, "tb_km_scan: %s: no header line", scan_f);
        r = $fgets(line, fe);
        if (r == 0 || line.substr(0, 1) != "# ") $fatal(1, "tb_km_scan: %s: no header line", ev_f);
        ps_ok = read_srow(fs);
        pe_ok = read_erow(fe);
    endfunction

    // one committed set: cases.txt (tbprep) for the symbols, the stage files for the expected values
    task automatic read_committed(input string dir, output int cnt);
        int    fc, fs, fe, r, paired, nbytes, ntr, nl, n, hdr;
        string id, frag;
        // verilator lint_off UNUSEDSIGNAL
        string db, callh, tok;      // read past
        // verilator lint_on UNUSEDSIGNAL
        frag_flags_t fl;
        fc = $fopen({dir, "/cases.txt"}, "r");
        if (fc == 0) $fatal(1, "tb_km_scan: cannot open %s/cases.txt", dir);
        open_set({dir, "/stages/scan.txt"}, {dir, "/stages/events.txt"}, fs, fe);
        cnt = 0;
        forever begin
            r = $fscanf(fc, "%s %s %d %d %s %s %d", id, db, paired, nbytes, frag, callh, ntr);
            if (r != 7) begin
                if ($feof(fc)) break;
                $fatal(1, "tb_km_scan: %s/cases.txt: unreadable line after case %0d", dir, cnt);
            end
            for (int t = 0; t < ntr; t++)
                if ($fscanf(fc, "%s", tok) != 1) $fatal(1, "tb_km_scan: %s: trace of %s", dir, id);
            if ($fscanf(fc, "%d", nl) != 1) $fatal(1, "tb_km_scan: %s: lookups of %s", dir, id);
            for (int t = 0; t < 3 * nl; t++)
                if ($fscanf(fc, "%s", tok) != 1) $fatal(1, "tb_km_scan: %s: lookups of %s", dir, id);
            if (frag.len() != 2 * nbytes || nbytes < 8) $fatal(1, "tb_km_scan: %s: frag_hex length", id);
            hdr = 0;
            for (int b = 3; b >= 0; b--) hdr = (hdr << 8) | (hexd(frag.getc(2 * b)) << 4) | hexd(frag.getc(2 * b + 1));
            if (hdr[31:24] != 8'd0) $fatal(1, "tb_km_scan: %s: reserved header bits", id);
            n = hdr & 32'hffffff;
            if (nbytes != (4 + (n + 1) / 2 + 7) / 8 * 8) $fatal(1, "tb_km_scan: %s: n %0d vs %0d bytes", id, n, nbytes);
            fsyms.delete();
            for (int j = 0; j < n; j++)
                fsyms.push_back(hexd(frag.getc((j % 2 == 0) ? 2 * (4 + j / 2) + 1 : 2 * (4 + j / 2))));
            fl = '{malformed: 1'b0, oversize: 1'b0, paired: paired != 0};
            push_expected(id, 1'b1, fs, fe);
            build_frag(fl, n, 1'b1);
            cnt++;
        end
        if (ps_ok || pe_ok) $fatal(1, "tb_km_scan: %s: stage rows left over (%s / %s)", dir, ps_id, pe_id);
        $fclose(fc);
        $fclose(fs);
        $fclose(fe);
    endtask

    task automatic read_random(input string dir, input int nscan, output int cnt);
        int    fi, fs, fe, r, drive;
        logic [3:0]  flags;
        logic [23:0] n;
        string id, syms;
        fi = $fopen({dir, "/rand_in.txt"}, "r");
        if (fi == 0) $fatal(1, "tb_km_scan: cannot open %s/rand_in.txt", dir);
        if ($fgets(syms, fi) == 0 || syms.substr(0, 1) != "# ") $fatal(1, "tb_km_scan: rand_in.txt: no header");
        open_set({dir, "/rand_scan.txt"}, {dir, "/rand_events.txt"}, fs, fe);
        cnt = 0;
        forever begin
            r = $fscanf(fi, "%s %h %h %d %s", id, flags, n, drive, syms);
            if (r != 5) begin
                if ($feof(fi)) break;
                $fatal(1, "tb_km_scan: rand_in.txt: unreadable line after %0d fragments", cnt);
            end
            if (flags[3]) $fatal(1, "tb_km_scan: %s: flags %h", id, flags);
            fsyms.delete();
            if (syms != "-")
                for (int j = 0; j < syms.len(); j++) fsyms.push_back(hexd(syms.getc(j)));
            if (!flags[2] && !flags[1] && 24'(fsyms.size()) != n) $fatal(1, "tb_km_scan: %s: n vs symbols", id);
            if (cnt >= nscan) n_skip_frag++;
            push_expected(id, cnt < nscan, fs, fe);
            build_frag(flags[2:0], int'(n), drive != 0);
            cnt++;
        end
        if (ps_ok || pe_ok) $fatal(1, "tb_km_scan: random: rows left over (%s / %s)", ps_id, pe_id);
        $fclose(fi);
        $fclose(fs);
        $fclose(fe);
    endtask

    task automatic wait_drain();
        int k;
        k = 0;
        while (bq.size() != 0 || xe.size() != 0 || xq.size() != 0 || in_valid) begin
            @(negedge clk);
            k++;
            if (k > 100_000_000) $fatal(1, "tb_km_scan: pass %0d never drained", pass);
        end
    endtask

    initial begin : gen
        string sets [5];
        int    want [5];
        string gdir, rdir;
        int    nrand, nscan, cnt;
        sets = '{"synth", "edge", "layout", "paired", "real"};
        want = '{240, 70, 30, 62, 300};
        if (!$value$plusargs("gen=%s", gdir)) $fatal(1, "tb_km_scan: +gen=<tb/gen> missing");
        if (!$value$plusargs("rand=%s", rdir)) $fatal(1, "tb_km_scan: +rand=<tb/gen/t7> missing");
        if (!$value$plusargs("nrand=%d", nrand)) nrand = 100_000;
        if (!$value$plusargs("nscan=%d", nscan)) nscan = 5_000;
        begin
            int k;
            k = 0;
            while (!rst_done) begin
                @(negedge clk);
                k++;
                if (k > 1000) $fatal(1, "tb_km_scan: the reset was not released in 1,000 cycles");
            end
        end
        for (int p = 0; p < 3; p++) begin
            pass = p;
            mode = (p == 0) ? 0 : 1;
            if (p < 2) begin
                for (int s = 0; s < 5; s++) begin
                    read_committed({gdir, "/", sets[s]}, cnt);
                    if (cnt != want[s]) $fatal(1, "tb_km_scan: set %s: %0d cases, expected %0d", sets[s], cnt, want[s]);
                    if (p == 0) n_set[s] = cnt;
                end
            end else begin
                read_random(rdir, nscan, cnt);
                if (cnt != nrand) $fatal(1, "tb_km_scan: %0d random fragments, expected %0d", cnt, nrand);
                n_rand = cnt;
            end
            wait_drain();
            $display("tb_km_scan: pass %0d done at cycle %0d: %0d events, %0d items checked so far", p, cyc, n_ev, n_items);
        end
        gen_done = 1'b1;
    end

    // ------------------------------------------------------------------------------- drive and check
    function automatic void check_ev(input event_t e);
        if (xe.size() == 0) $fatal(1, "tb_km_scan: cycle %0d: an event with none expected: kind %0d pos %0d", cyc,
                                   e.kind, e.pos);
        if (e !== xe[0])
            $fatal(1, "tb_km_scan: %s event #%0d: kind %0d pos %0d mm %h fl %b, expected kind %0d pos %0d mm %h fl %b",
                   xid[0], n_ev, e.kind, e.pos, e.mm, e.fl, xe[0].kind, xe[0].pos, xe[0].mm, xe[0].fl);
        n_kind[e.kind]++;
        void'(xe.pop_front());
        n_ev++;
        if (e.kind == EV_FEND) begin
            if (mode == 0) begin
                if (int'(cyc - fe_t[0]) < lat_ev_min) lat_ev_min = int'(cyc - fe_t[0]);
                if (int'(cyc - fe_t[0]) > lat_ev_max) lat_ev_max = int'(cyc - fe_t[0]);
            end
            void'(fe_t.pop_front());
            void'(xid.pop_front());
        end
    endfunction

    function automatic void check_scan();
        for (int i = 0; i < W; i++) begin
            if (!sc.item[i]) continue;
            if (xq.size() == 0) $fatal(1, "tb_km_scan: cycle %0d: an item with none expected", cyc);
            if (xq[0].skip) continue;
            if (xq[0].fend) $fatal(1, "tb_km_scan: %s: an item beyond the expected ones (lane %0d)", xid[0], i);
            if (sc.amb[i] !== xq[0].amb || (!xq[0].amb && sc.mm[i] !== xq[0].mm))
                $fatal(1, "tb_km_scan: item #%0d (lane %0d): amb %b mm %h, expected amb %b mm %h", n_items, i,
                       sc.amb[i], sc.mm[i], xq[0].amb, xq[0].mm);
            void'(xq.pop_front());
            n_items++;
        end
        if (sc.frag_end) begin
            if (xq.size() == 0 || !(xq[0].fend || xq[0].skip))
                $fatal(1, "tb_km_scan: cycle %0d: fragment end on the scan link with items still expected", cyc);
            void'(xq.pop_front());
            if (mode == 0) begin
                if (int'(cyc - fs_t[0]) < lat_sc_min) lat_sc_min = int'(cyc - fs_t[0]);
                if (int'(cyc - fs_t[0]) > lat_sc_max) lat_sc_max = int'(cyc - fs_t[0]);
            end
            void'(fs_t.pop_front());
        end
    endfunction

    initial begin : drive
        logic [63:0] rng = 64'h0123456789abcdef;
        int          pin = 100, pout = 100;
        bit          taken = 1'b0;
        longint      last_prog = 0;
        rst_n = 1'b0; in_valid = 1'b0; in_beat = '0; ev_ready = 2'b00;
        repeat (4) @(negedge clk);
        rst_n = 1'b1;
        rst_done = 1'b1;
        forever begin
            @(negedge clk);
            cyc++;
            if (cyc > CYC_LIMIT) $fatal(1, "tb_km_scan: cycle budget exhausted");
            if (mode != 0 && cyc % 1000 == 0) begin
                rng = xs64(rng);
                case (rng % 7)
                    0: begin pin = 50;  pout = 50;  end
                    1: begin pin = 90;  pout = 15;  end
                    2: begin pin = 20;  pout = 90;  end
                    3: begin pin = 100; pout = 0;   end
                    4: begin pin = 0;   pout = 100; end
                    default: begin pin = 100; pout = 100; end
                endcase
            end
            // event output side
            rng = xs64(rng);
            if (mode == 0) ev_ready = 2'b11;
            else ev_ready = {int'(rng[63:32] % 32'd100) < pout, int'(rng[31:0] % 32'd100) < pout};
            if (ev_valid[1] && !ev_valid[0]) $fatal(1, "tb_km_scan: cycle %0d: out_valid 10", cyc);
            if (ev_valid[0] && ev_ready[0]) begin
                check_ev(ev[0]);
                if (ev_valid[1] && ev_ready[1]) check_ev(ev[1]);
                last_prog = cyc;
            end
            // scan link (internal)
            if (sc_valid && sc_ready) check_scan();
            // input side: a beat not taken stays presented
            if (!in_valid || taken) begin
                rng = xs64(rng);
                in_valid = bq.size() != 0 && (mode == 0 || (rng[31:0] % 100) < 32'(pin));
                if (in_valid) in_beat = bq[0];
            end
            taken = in_valid && in_ready;
            if (in_valid && !in_ready && mode == 0) p0_stall++;
            if (taken) begin
                void'(bq.pop_front());
                beats_all++;
                syms_all += longint'(in_beat.nvalid);
                if (mode == 0) begin
                    if (p0_first < 0) p0_first = cyc;
                    p0_last = cyc;
                    p0_beats++;
                    p0_syms += longint'(in_beat.nvalid);
                end
                if (in_beat.frag_end) begin
                    fe_t.push_back(cyc);
                    fs_t.push_back(cyc);
                end
                last_prog = cyc;
            end
            if (bq.size() == 0 && xe.size() == 0) last_prog = cyc;
            if (cyc - last_prog > longint'(STALL_MAX))
                $fatal(1, "tb_km_scan: no progress for %0d cycles (%0d beats, %0d events pending)", STALL_MAX,
                       bq.size(), xe.size());
            if (gen_done && bq.size() == 0 && xe.size() == 0 && xq.size() == 0 && !in_valid) begin
                real sym_rate, beat_rate;
                int  ncase;
                ncase = n_set[0] + n_set[1] + n_set[2] + n_set[3] + n_set[4];
                if (ncase != 702) $fatal(1, "tb_km_scan: %0d committed cases, expected 702", ncase);
                sym_rate  = real'(p0_syms) / real'(p0_last - p0_first + 1);
                beat_rate = real'(p0_beats) / real'(p0_last - p0_first + 1);
                $display("tb_km_scan: sets synth %0d edge %0d layout %0d paired %0d real %0d (x2 passes), random %0d",
                         n_set[0], n_set[1], n_set[2], n_set[3], n_set[4], n_rand);
                $display("tb_km_scan: %0d events checked (GROUP %0d REP %0d AMBIG %0d MATE %0d FEND %0d), %0d items checked, %0d random fragments' items not checked (past +nscan)",
                         n_ev, n_kind[0], n_kind[1], n_kind[2], n_kind[3], n_kind[4], n_items, n_skip_frag);
                $display("tb_km_scan: pass 0 (canonical beats, no back-pressure): %0d beats, %0d symbols in %0d cycles = %0.4f beats/cycle, %0.4f symbols/cycle; in_ready low %0d cycles",
                         p0_beats, p0_syms, p0_last - p0_first + 1, beat_rate, sym_rate, p0_stall);
                $display("tb_km_scan: latency (frag_end beat accepted -> scan link handshake) min %0d max %0d, (-> FEND popped) min %0d max %0d cycles",
                         lat_sc_min, lat_sc_max, lat_ev_min, lat_ev_max);
                $display("PASS tb_km_scan %0d cases + %0d random (%0d events, %0d items; %0.3f symbols/cycle canonical; latency %0d / %0d cycles)",
                         ncase, n_rand, n_ev, n_items, sym_rate, lat_sc_min, lat_ev_min);
                $finish;
            end
        end
    end

endmodule

`default_nettype wire
