// SPDX-License-Identifier: Apache-2.0
// tb_prims (kmer Gate 2 Task 12b): every model of prims_vl.v (renamed <name>_vl by xsim_prims.sh) beside AMD's unisim, random inputs, all outputs
// compared before every falling edge. The configurations are those that prims_vl.v accepts and a kmer netlist uses; a new one is added here first.
`timescale 1ps/1ps
module tb_prims;
    parameter int N = 6000;
    reg clk = 0;
    int errs = 0, cmps = 0, xs = 0;
    reg run = 0;
    initial begin #200000; run = 1; forever #2000 clk = ~clk; end
    // the comparison: skipped where AMD's output has an X (a collision, counted)
    task automatic cmp(input string n, input [575:0] a, v);
        cmps++;
        if (^a === 1'bx) xs++;
        else if (a !== v) begin errs++; if (errs < 30) $display("DIFFERS %s at %0t: unisim %h model %h", n, $time, a, v); end
    endtask
`define R(W) W'({$urandom, $urandom, $urandom})
    // ---------------------------------------------------------------------------- combinational
    reg [5:0] i6 = 0; reg [7:0] di = 0, s = 0; reg ci = 0;
    wire [1:0] l6, l5, l4, l3, l2, l1, m7, m8;
    wire [15:0] co, o;
`define TWO(M, PAR, INST, CONN) M PAR INST``_a CONN(0) ; M``_vl PAR INST``_v CONN(1) ;
`define C6(K) (.O(l6[K]), .I0(i6[0]), .I1(i6[1]), .I2(i6[2]), .I3(i6[3]), .I4(i6[4]), .I5(i6[5]))
    LUT6 #(.INIT(64'h9E3779B97F4A7C15)) x6a `C6(0); LUT6_vl #(.INIT(64'h9E3779B97F4A7C15)) x6v `C6(1);
`define C5(K) (.O(l5[K]), .I0(i6[0]), .I1(i6[1]), .I2(i6[2]), .I3(i6[3]), .I4(i6[4]))
    LUT5 #(.INIT(32'hC2B2AE35)) x5a `C5(0); LUT5_vl #(.INIT(32'hC2B2AE35)) x5v `C5(1);
`define C4(K) (.O(l4[K]), .I0(i6[0]), .I1(i6[1]), .I2(i6[2]), .I3(i6[3]))
    LUT4 #(.INIT(16'hB1E4)) x4a `C4(0); LUT4_vl #(.INIT(16'hB1E4)) x4v `C4(1);
`define C3(K) (.O(l3[K]), .I0(i6[0]), .I1(i6[1]), .I2(i6[2]))
    LUT3 #(.INIT(8'hB4)) x3a `C3(0); LUT3_vl #(.INIT(8'hB4)) x3v `C3(1);
    LUT2 #(.INIT(4'h2)) x2a (.O(l2[0]), .I0(i6[0]), .I1(i6[1])); LUT2_vl #(.INIT(4'h2)) x2v (.O(l2[1]), .I0(i6[0]), .I1(i6[1]));
    LUT1 #(.INIT(2'h1)) x1a (.O(l1[0]), .I0(i6[0])); LUT1_vl #(.INIT(2'h1)) x1v (.O(l1[1]), .I0(i6[0]));
    MUXF7 x7a (.O(m7[0]), .I0(i6[0]), .I1(i6[1]), .S(i6[2])); MUXF7_vl x7v (.O(m7[1]), .I0(i6[0]), .I1(i6[1]), .S(i6[2]));
    MUXF8 x8a (.O(m8[0]), .I0(i6[0]), .I1(i6[1]), .S(i6[2])); MUXF8_vl x8v (.O(m8[1]), .I0(i6[0]), .I1(i6[1]), .S(i6[2]));
    CARRY8 #(.CARRY_TYPE("SINGLE_CY8")) xca (.CO(co[7:0]), .O(o[7:0]), .CI(ci), .CI_TOP(1'b0), .DI(di), .S(s));
    CARRY8_vl #(.CARRY_TYPE("SINGLE_CY8")) xcv (.CO(co[15:8]), .O(o[15:8]), .CI(ci), .CI_TOP(1'b0), .DI(di), .S(s));
    // ---------------------------------------------------------------------------- registers, SRL
    reg ce = 0, r = 0, dd = 0;
    wire [1:0] q0, q1, qs, sr;
    FDRE #(.INIT(1'b0)) f0a (.Q(q0[0]), .C(clk), .CE(ce), .D(dd), .R(r)); FDRE_vl #(.INIT(1'b0)) f0v (.Q(q0[1]), .C(clk), .CE(ce), .D(dd), .R(r));
    FDRE #(.INIT(1'b1)) f1a (.Q(q1[0]), .C(clk), .CE(ce), .D(dd), .R(r)); FDRE_vl #(.INIT(1'b1)) f1v (.Q(q1[1]), .C(clk), .CE(ce), .D(dd), .R(r));
    FDSE #(.INIT(1'b1)) fsa (.Q(qs[0]), .C(clk), .CE(ce), .D(dd), .S(r)); FDSE_vl #(.INIT(1'b1)) fsv (.Q(qs[1]), .C(clk), .CE(ce), .D(dd), .S(r));
    SRL16E #(.INIT(16'h0000)) sra (.Q(sr[0]), .A0(i6[0]), .A1(i6[1]), .A2(i6[2]), .A3(i6[3]), .CE(ce), .CLK(clk), .D(dd));
    SRL16E_vl #(.INIT(16'h0000)) srv (.Q(sr[1]), .A0(i6[0]), .A1(i6[1]), .A2(i6[2]), .A3(i6[3]), .CE(ce), .CLK(clk), .D(dd));
    // ---------------------------------------------------------------------------- LUTRAM (addresses from a small range, so that reads hit writes)
    reg [7:0][5:0] ad = 0; reg [15:0] dm = 0; reg we = 0;
    wire [15:0] o16a, o16v; wire [7:0] o32a, o32v, o64a, o64v; wire [3:0] o4a, o4v; wire [1:0] oxa, oxv;
`define A8(W) .ADDRA(ad[0][W:0]), .ADDRB(ad[1][W:0]), .ADDRC(ad[2][W:0]), .ADDRD(ad[3][W:0]), .ADDRE(ad[4][W:0]), .ADDRF(ad[5][W:0]), .ADDRG(ad[6][W:0]), .ADDRH(ad[7][W:0])
`define C16(O) (.DOA(O[1:0]), .DOB(O[3:2]), .DOC(O[5:4]), .DOD(O[7:6]), .DOE(O[9:8]), .DOF(O[11:10]), .DOG(O[13:12]), .DOH(O[15:14]), `A8(4), \
        .DIA(dm[1:0]), .DIB(dm[3:2]), .DIC(dm[5:4]), .DID(dm[7:6]), .DIE(dm[9:8]), .DIF(dm[11:10]), .DIG(dm[13:12]), .DIH(dm[15:14]), .WCLK(clk), .WE(we))
    RAM32M16 r16a `C16(o16a); RAM32M16_vl r16v `C16(o16v);
`define C32(O) (.DOA(O[1:0]), .DOB(O[3:2]), .DOC(O[5:4]), .DOD(O[7:6]), .ADDRA(ad[0][4:0]), .ADDRB(ad[1][4:0]), .ADDRC(ad[2][4:0]), .ADDRD(ad[7][4:0]), \
        .DIA(dm[1:0]), .DIB(dm[3:2]), .DIC(dm[5:4]), .DID(dm[7:6]), .WCLK(clk), .WE(we))
    RAM32M r32a `C32(o32a); RAM32M_vl r32v `C32(o32v);
`define C64(O) (.DOA(O[0]), .DOB(O[1]), .DOC(O[2]), .DOD(O[3]), .DOE(O[4]), .DOF(O[5]), .DOG(O[6]), .DOH(O[7]), `A8(5), \
        .DIA(dm[0]), .DIB(dm[1]), .DIC(dm[2]), .DID(dm[3]), .DIE(dm[4]), .DIF(dm[5]), .DIG(dm[6]), .DIH(dm[7]), .WCLK(clk), .WE(we))
    RAM64M8 r64a `C64(o64a); RAM64M8_vl r64v `C64(o64v);
`define C64M(O) (.DOA(O[0]), .DOB(O[1]), .DOC(O[2]), .DOD(O[3]), .ADDRA(ad[0]), .ADDRB(ad[1]), .ADDRC(ad[2]), .ADDRD(ad[7]), .DIA(dm[0]), .DIB(dm[1]), .DIC(dm[2]), .DID(dm[3]), .WCLK(clk), .WE(we))
    RAM64M rma `C64M(o4a); RAM64M_vl rmv `C64M(o4v);
`define CX(O) (.DPO(O[0]), .SPO(O[1]), .A0(ad[7][0]), .A1(ad[7][1]), .A2(ad[7][2]), .A3(ad[7][3]), .A4(ad[7][4]), .D(dm[0]), \
        .DPRA0(ad[0][0]), .DPRA1(ad[0][1]), .DPRA2(ad[0][2]), .DPRA3(ad[0][3]), .DPRA4(ad[0][4]), .WCLK(clk), .WE(we))
    RAM32X1D rxa `CX(oxa); RAM32X1D_vl rxv `CX(oxv);
    // ---------------------------------------------------------------------------- DSP48E2: a sender on PCIN and a receiver
    reg [29:0] A = 0; reg [17:0] B = 0; reg [47:0] C = 0; reg [3:0] dce = 0;
    localparam int ND = 10;
    localparam int AR_ [ND] = '{1, 2, 2, 1, 2, 1, 2, 2, 1, 0};
    localparam int BR_ [ND] = '{0, 2, 1, 1, 2, 2, 2, 0, 1, 0};
    localparam int CR_ [ND] = '{1, 1, 1, 1, 1, 1, 1, 0, 0, 0};
    localparam int MR_ [ND] = '{1, 1, 0, 1, 1, 0, 1, 0, 1, 0};
    localparam int PR_ [ND] = '{1, 0, 1, 1, 1, 1, 0, 1, 1, 0};
    localparam logic [8:0] OPM [ND] = '{9'h005, 9'h015, 9'h055, 9'h025, 9'h035, 9'h065, 9'h055, 9'h033, 9'h015, 9'h035};
    localparam bit SB [ND] = '{0, 0, 0, 0, 0, 0, 0, 1, 1, 0};
    wire [47:0] pa [ND], pv [ND], ca [ND], cv [ND];
`define DP(M, I, P_, PC, PI) M #(.ACASCREG(AR_[g] == 0 ? 0 : 1), .ADREG(1), .ALUMODEREG(0), .AREG(AR_[g]), .BCASCREG(BR_[g] == 0 ? 0 : 1), .BREG(BR_[g]), .CARRYINREG(0), .CARRYINSELREG(0), \
        .CREG(CR_[g]), .DREG(1), .INMODEREG(0), .MREG(MR_[g]), .OPMODEREG(0), .PREG(PR_[g]), .USE_MULT(OPM[g][3:0] == 4'h5 ? "MULTIPLY" : "NONE")) I ( \
        .ACOUT(), .BCOUT(), .CARRYCASCOUT(), .CARRYOUT(), .MULTSIGNOUT(), .OVERFLOW(), .P(P_), .PATTERNBDETECT(), .PATTERNDETECT(), .PCOUT(PC), .UNDERFLOW(), .XOROUT(), \
        .A(A), .ACIN(30'd0), .ALUMODE({2'b00, {2{SB[g]}}}), .B(B), .BCIN(18'd0), .C(C), .CARRYCASCIN(1'b0), .CARRYIN(1'b0), .CARRYINSEL(3'd0), \
        .CEA1(dce[0]), .CEA2(dce[1]), .CEAD(1'b0), .CEALUMODE(1'b0), .CEB1(dce[0]), .CEB2(dce[1]), .CEC(dce[2]), .CECARRYIN(1'b0), .CECTRL(1'b0), .CED(1'b0), .CEINMODE(1'b0), \
        .CEM(MR_[g] != 0 && dce[1]), .CEP(PR_[g] != 0 && dce[3]), .CLK(clk), .D(27'd0), .INMODE(5'd0), .MULTSIGNIN(1'b0), .OPMODE(OPM[g]), .PCIN(PI), \
        .RSTA(1'b0), .RSTALLCARRYIN(1'b0), .RSTALUMODE(1'b0), .RSTB(1'b0), .RSTC(1'b0), .RSTCTRL(1'b0), .RSTD(1'b0), .RSTINMODE(1'b0), .RSTM(1'b0), .RSTP(1'b0));
    for (genvar g = 0; g < ND; g++) begin : gd
        if (g == 0) begin `DP(DSP48E2, a, pa[g], ca[g], 48'd0) `DP(DSP48E2_vl, v, pv[g], cv[g], 48'd0) end
        else begin `DP(DSP48E2, a, pa[g], ca[g], ca[g-1]) `DP(DSP48E2_vl, v, pv[g], cv[g], cv[g-1]) end
    end
    // ---------------------------------------------------------------------------- block RAM
    reg [14:0] ba = 0, bb = 0; reg [31:0] bda = 0, bdb = 0; reg [3:0] bpa = 0, bpb = 0; reg ea = 0, eb = 0; reg [3:0] wa = 0; reg [7:0] wb = 0;
    localparam int NB = 5;                 // 72 SDP; 36 TDP write-first; 36 TDP read-first; 36 A write only, B read; 36 A read, B write
    wire [71:0] xa [NB], xv [NB];
    localparam int RA [NB] = '{72, 36, 36, 36, 36}, RB [NB] = '{0, 36, 36, 36, 0}, WA_ [NB] = '{0, 36, 36, 36, 0}, WB_ [NB] = '{72, 36, 36, 36, 36};
`define BP .SIM_COLLISION_CHECK("GENERATE_X_ONLY"), .CASCADE_ORDER_A("NONE"), .CASCADE_ORDER_B("NONE"), .CLOCK_DOMAINS("COMMON"), .DOA_REG(0), .DOB_REG(0), .WRITE_MODE_A("READ_FIRST"), .WRITE_MODE_B(g == 1 ? "WRITE_FIRST" : "READ_FIRST")
`define BC(W, Q, D) .DOUTADOUT(Q[W-1:0]), .DOUTBDOUT(Q[2*W-1:W]), .ADDRENA(1'b1), .ADDRENB(1'b1), \
        .CASDIMUXA(1'b0), .CASDIMUXB(1'b0), .CASDINA(W'(0)), .CASDINB(W'(0)), .CASDINPA(D'(0)), .CASDINPB(D'(0)), .CASDOMUXA(1'b0), .CASDOMUXB(1'b0), .CASDOMUXEN_A(1'b1), .CASDOMUXEN_B(1'b1), \
        .CASOREGIMUXA(1'b0), .CASOREGIMUXB(1'b0), .CASOREGIMUXEN_A(1'b1), .CASOREGIMUXEN_B(1'b1), .CLKARDCLK(clk), .CLKBWRCLK(clk), .DINADIN(bda[W-1:0]), .DINBDIN(bdb[W-1:0]), \
        .DINPADINP(bpa[D-1:0]), .DINPBDINP(bpb[D-1:0]), .ENARDEN(ea), .ENBWREN(eb), .REGCEAREGCE(1'b1), .REGCEB(1'b1), .RSTRAMARSTRAM(1'b0), .RSTRAMB(1'b0), .RSTREGARSTREG(1'b0), .RSTREGB(1'b0), .SLEEP(1'b0)
`define B36(M, I, Q) M #(`BP, .READ_WIDTH_A(RA[g]), .READ_WIDTH_B(RB[g]), .WRITE_WIDTH_A(WA_[g]), .WRITE_WIDTH_B(WB_[g])) I (`BC(32, Q, 4), .DOUTPADOUTP(Q[67:64]), .DOUTPBDOUTP(Q[71:68]), \
        .ADDRARDADDR(ba), .ADDRBWRADDR(bb), .CASINDBITERR(1'b0), .CASINSBITERR(1'b0), .ECCPIPECE(1'b1), .INJECTDBITERR(1'b0), .INJECTSBITERR(1'b0), .WEA(WA_[g] == 0 ? 4'd0 : wa), .WEBWE(WB_[g] == 72 ? wb : {4'd0, wb[3:0]}))
    for (genvar g = 0; g < NB; g++) begin : gb
        `B36(RAMB36E2, a, xa[g]); `B36(RAMB36E2_vl, v, xv[g]);
    end
    wire [35:0] ya [NB], yv [NB];
`define B18(M, I, Q) M #(`BP, .READ_WIDTH_A(RA[g] / 2), .READ_WIDTH_B(RB[g] / 2), .WRITE_WIDTH_A(WA_[g] / 2), .WRITE_WIDTH_B(WB_[g] / 2)) I (`BC(16, Q, 2), .DOUTPADOUTP(Q[33:32]), .DOUTPBDOUTP(Q[35:34]), \
        .ADDRARDADDR(ba[13:0]), .ADDRBWRADDR(bb[13:0]), .WEA(WA_[g] == 0 ? 2'd0 : wa[1:0]), .WEBWE(WB_[g] == 72 ? wb[3:0] : {2'd0, wb[1:0]}))
    for (genvar g = 0; g < NB; g++) begin : gc
        `B18(RAMB18E2, a, ya[g]); `B18(RAMB18E2_vl, v, yv[g]);
    end
    // ---------------------------------------------------------------------------- URAM: chains of four, both parity modes, output register or not
    reg [22:0] ua = 0, ub = 0; reg [8:0] uwa = 0, uwb = 0; reg [71:0] uda = 0, udb = 0; reg uea = 0, ueb = 0, ura = 0, urb = 0;
    localparam int NU = 4;
    wire [287:0] za [NU], zv [NU];                       // DOUT_A, DOUT_B of the last block, and of the third
    typedef struct packed { logic [22:0] a; logic [8:0] w; logic [71:0] di, d; logic e, ac, r; } cas_t;
`define UR(M, I, CI, CO, Z) M #(.CASCADE_ORDER_A(h == 0 ? "FIRST" : h == 3 ? "LAST" : "MIDDLE"), .CASCADE_ORDER_B(h == 0 ? "FIRST" : h == 3 ? "LAST" : "MIDDLE"), \
        .BWE_MODE_A(g[0] ? "PARITY_INDEPENDENT" : "PARITY_INTERLEAVED"), .BWE_MODE_B(g[0] ? "PARITY_INDEPENDENT" : "PARITY_INTERLEAVED"), .OREG_A(g[1] ? "TRUE" : "FALSE"), .OREG_B(g[1] ? "TRUE" : "FALSE"), \
        .SELF_ADDR_A(11'(h)), .SELF_ADDR_B(11'(h)), .SELF_MASK_A(11'h7FC), .SELF_MASK_B(11'h7FC), .NUM_UNIQUE_SELF_ADDR_A(4), .NUM_UNIQUE_SELF_ADDR_B(4), .NUM_URAM_IN_MATRIX(4)) I ( \
        .CAS_OUT_ADDR_A(CO[0][h].a), .CAS_OUT_ADDR_B(CO[1][h].a), .CAS_OUT_BWE_A(CO[0][h].w), .CAS_OUT_BWE_B(CO[1][h].w), .CAS_OUT_DIN_A(CO[0][h].di), .CAS_OUT_DIN_B(CO[1][h].di), \
        .CAS_OUT_DOUT_A(CO[0][h].d), .CAS_OUT_DOUT_B(CO[1][h].d), .CAS_OUT_EN_A(CO[0][h].e), .CAS_OUT_EN_B(CO[1][h].e), .CAS_OUT_RDACCESS_A(CO[0][h].ac), .CAS_OUT_RDACCESS_B(CO[1][h].ac), \
        .CAS_OUT_RDB_WR_A(CO[0][h].r), .CAS_OUT_RDB_WR_B(CO[1][h].r), .CAS_OUT_DBITERR_A(), .CAS_OUT_DBITERR_B(), .CAS_OUT_SBITERR_A(), .CAS_OUT_SBITERR_B(), .DBITERR_A(), .DBITERR_B(), \
        .DOUT_A(Z[h][0]), .DOUT_B(Z[h][1]), .RDACCESS_A(), .RDACCESS_B(), .SBITERR_A(), .SBITERR_B(), .ADDR_A(ua), .ADDR_B(ub), .BWE_A(uwa), .BWE_B(uwb), \
        .CAS_IN_ADDR_A(CI[0][h].a), .CAS_IN_ADDR_B(CI[1][h].a), .CAS_IN_BWE_A(CI[0][h].w), .CAS_IN_BWE_B(CI[1][h].w), .CAS_IN_DBITERR_A(1'b0), .CAS_IN_DBITERR_B(1'b0), \
        .CAS_IN_DIN_A(CI[0][h].di), .CAS_IN_DIN_B(CI[1][h].di), .CAS_IN_DOUT_A(CI[0][h].d), .CAS_IN_DOUT_B(CI[1][h].d), .CAS_IN_EN_A(CI[0][h].e), .CAS_IN_EN_B(CI[1][h].e), \
        .CAS_IN_RDACCESS_A(CI[0][h].ac), .CAS_IN_RDACCESS_B(CI[1][h].ac), .CAS_IN_RDB_WR_A(CI[0][h].r), .CAS_IN_RDB_WR_B(CI[1][h].r), .CAS_IN_SBITERR_A(1'b0), .CAS_IN_SBITERR_B(1'b0), \
        .CLK(clk), .DIN_A(uda), .DIN_B(udb), .EN_A(uea), .EN_B(ueb), .INJECT_DBITERR_A(1'b0), .INJECT_DBITERR_B(1'b0), .INJECT_SBITERR_A(1'b0), .INJECT_SBITERR_B(1'b0), \
        .OREG_CE_A(1'b1), .OREG_CE_B(1'b1), .OREG_ECC_CE_A(1'b1), .OREG_ECC_CE_B(1'b1), .RDB_WR_A(ura), .RDB_WR_B(urb), .RST_A(1'b0), .RST_B(1'b0), .SLEEP(1'b0));
    for (genvar g = 0; g < NU; g++) begin : gu
        cas_t ao [2][4], vo [2][4], ain [2][4], vin [2][4];
        wire [71:0] zza [4][2], zzv [4][2];
        for (genvar h = 0; h < 4; h++) begin : gh
            for (genvar p = 0; p < 2; p++) begin : gp
                if (h == 0) begin assign ain[p][h] = '0; assign vin[p][h] = '0; end
                else begin assign ain[p][h] = ao[p][h-1]; assign vin[p][h] = vo[p][h-1]; end
            end
            `UR(URAM288, a, ain, ao, zza) `UR(URAM288_vl, v, vin, vo, zzv)
        end
        assign za[g] = {zza[3][0], zza[3][1], zza[2][0], zza[2][1]};
        assign zv[g] = {zzv[3][0], zzv[3][1], zzv[2][0], zzv[2][1]};
    end
    // ---------------------------------------------------------------------------- stimulus and comparison
    initial begin
        wait (run);
        for (int n = 0; n < N; n++) begin
            @(negedge clk);
            #1000;
            if (n > 0) begin
                cmp("LUT6", l6[0], l6[1]); cmp("LUT5", l5[0], l5[1]); cmp("LUT4", l4[0], l4[1]); cmp("LUT3", l3[0], l3[1]); cmp("LUT2", l2[0], l2[1]); cmp("LUT1", l1[0], l1[1]);
                cmp("MUXF7", m7[0], m7[1]); cmp("MUXF8", m8[0], m8[1]); cmp("CARRY8", {co[7:0], o[7:0]}, {co[15:8], o[15:8]});
                cmp("FDRE0", q0[0], q0[1]); cmp("FDRE1", q1[0], q1[1]); cmp("FDSE", qs[0], qs[1]); cmp("SRL16E", sr[0], sr[1]);
                cmp("RAM32M16", o16a, o16v); cmp("RAM32M", o32a, o32v); cmp("RAM64M8", o64a, o64v); cmp("RAM64M", o4a, o4v); cmp("RAM32X1D", oxa, oxv);
                for (int g = 0; g < ND; g++) begin cmp($sformatf("DSP P %0d", g), pa[g], pv[g]); cmp($sformatf("DSP PCOUT %0d", g), ca[g], cv[g]); end
                for (int g = 0; g < NB; g++) begin
                    if (RB[g] == 0 && RA[g] != 72) begin
                        cmp($sformatf("RAMB36 A %0d", g), {xa[g][67:64], xa[g][31:0]}, {xv[g][67:64], xv[g][31:0]}); cmp($sformatf("RAMB18 A %0d", g), {ya[g][33:32], ya[g][15:0]}, {yv[g][33:32], yv[g][15:0]});
                    end else begin
                        cmp($sformatf("RAMB36 A %0d", g), {xa[g][67:64], xa[g][31:0]}, {xv[g][67:64], xv[g][31:0]}); cmp($sformatf("RAMB36 B %0d", g), {xa[g][71:68], xa[g][63:32]}, {xv[g][71:68], xv[g][63:32]});
                        cmp($sformatf("RAMB18 A %0d", g), {ya[g][33:32], ya[g][15:0]}, {yv[g][33:32], yv[g][15:0]}); cmp($sformatf("RAMB18 B %0d", g), {ya[g][35:34], ya[g][31:16]}, {yv[g][35:34], yv[g][31:16]});
                    end
                end
                for (int g = 0; g < NU; g++) cmp($sformatf("URAM %0d", g), za[g], zv[g]);
            end
            i6 = `R(6); di = `R(8); s = `R(8) | `R(8); ci = `R(1); ce = `R(2) != 0; r = `R(4) == 0; dd = `R(1);
            for (int k = 0; k < 8; k++) ad[k] = `R(6) & (n % 3 == 0 ? 6'h23 : n % 3 == 1 ? 6'h1C : 6'h3F);  // few low, few high, or all address bits
            dm = `R(16); we = `R(1);
            A = `R(30); B = `R(18); C = `R(48); dce = `R(4) | `R(4);
            ba = {`R(1), 4'd0, `R(3), `R(7)}; bb = {`R(1), 4'd0, `R(3), `R(7)}; bda = `R(32); bdb = `R(32); bpa = `R(4); bpb = `R(4);
            ea = `R(2) != 0; eb = `R(2) != 0; wa = `R(4) & {4{`R(1)}}; wb = `R(8) & {8{`R(1)}};
            if (ba[13:5] == bb[13:5]) wa = 0;                 // two writes at one address: undefined in the device, prims_vl.v inverts the data
            ua = {9'd0, `R(2), 9'd0, `R(3)}; ub = {9'd0, `R(2), 9'd0, `R(3)}; uwa = `R(9) | `R(9); uwb = `R(9) | `R(9); uda = `R(72); udb = `R(72);
            uea = `R(2) != 0; ueb = `R(2) != 0; ura = `R(1); urb = `R(2) == 0;
        end
        $display("PRIMS %s: %0d comparisons, %0d differ, %0d skipped (X in the unisim: a block RAM collision)", errs == 0 ? "OK" : "WRONG", cmps, errs, xs);
        $finish;
    end
endmodule
