// SPDX-License-Identifier: Apache-2.0
// prims_vl: the UltraScale+ primitives of a kmer funcsim netlist as zero-delay, two-state models for Verilator (Gate 2 Task 12b).
// Written from UG974 / UG579 / UG573 and compared in xsim with AMD's unisims, primitive by primitive (tb_prims.sv, xsim_prims.sh) and as a
// whole netlist (xsim_batch.sh and vl_batch.sh on the same batch). Only the configurations a kmer netlist uses are modelled: anything else ends
// the simulation at time 0 with "prims_vl:", never runs with a wrong model. A block RAM read that collides with a write of a port that is not
// READ_FIRST returns the inverted data (UG573: undefined; AMD's unisim: X); rams.py shows that a netlist has no such port.
// verilator lint_off DECLFILENAME
`timescale 1ps/1ps
`define KM_BAD(COND) generate if (COND) begin : g_bad initial $fatal(1, "prims_vl: %m: a configuration that is not modelled"); end endgenerate
module GND (output G); assign G = 1'b0; endmodule
module VCC (output P); assign P = 1'b1; endmodule
module LUT1 #(parameter [1:0] INIT = 0) (output O, input I0); assign O = INIT[I0]; endmodule
module LUT2 #(parameter [3:0] INIT = 0) (output O, input I0, I1); assign O = INIT[{I1, I0}]; endmodule
module LUT3 #(parameter [7:0] INIT = 0) (output O, input I0, I1, I2); assign O = INIT[{I2, I1, I0}]; endmodule
module LUT4 #(parameter [15:0] INIT = 0) (output O, input I0, I1, I2, I3); assign O = INIT[{I3, I2, I1, I0}]; endmodule
module LUT5 #(parameter [31:0] INIT = 0) (output O, input I0, I1, I2, I3, I4); assign O = INIT[{I4, I3, I2, I1, I0}]; endmodule
module LUT6 #(parameter [63:0] INIT = 0) (output O, input I0, I1, I2, I3, I4, I5); assign O = INIT[{I5, I4, I3, I2, I1, I0}]; endmodule
module MUXF7 (output O, input I0, I1, S); assign O = S ? I1 : I0; endmodule
module MUXF8 (output O, input I0, I1, S); assign O = S ? I1 : I0; endmodule

module CARRY8 #(parameter CARRY_TYPE = "SINGLE_CY8") (output [7:0] CO, output [7:0] O, input CI, CI_TOP, input [7:0] DI, S);
    // a carry chain is an addition: with G = DI & ~S, CO[i] = S[i] ? CO[i-1] : DI[i]
    function automatic [8:0] cy(input [7:0] di, s, input ci);
        reg c;
        integer i;
        begin
            c = ci;
            cy[0] = ci;
            for (i = 0; i < 8; i = i + 1) begin c = s[i] ? c : di[i]; cy[i+1] = c; end
        end
    endfunction
    wire [8:0] c = cy(DI, S, CI);
    assign CO = c[8:1];
    assign O = S ^ c[7:0];
    `KM_BAD(CARRY_TYPE != "SINGLE_CY8")
endmodule

module FDRE #(parameter [0:0] INIT = 0, IS_C_INVERTED = 0, IS_D_INVERTED = 0, IS_R_INVERTED = 0) (output Q, input C, CE, D, R);
    reg q = INIT;
    assign Q = q;
    always @(posedge C) if (R ^ IS_R_INVERTED) q <= 1'b0; else if (CE) q <= D ^ IS_D_INVERTED;
    generate if (IS_C_INVERTED) begin : g_bad initial $fatal(1, "FDRE: inverted clock"); end endgenerate
endmodule
module FDSE #(parameter [0:0] INIT = 1, IS_C_INVERTED = 0, IS_D_INVERTED = 0, IS_S_INVERTED = 0) (output Q, input C, CE, D, S);
    reg q = INIT;
    assign Q = q;
    always @(posedge C) if (S ^ IS_S_INVERTED) q <= 1'b1; else if (CE) q <= D ^ IS_D_INVERTED;
    generate if (IS_C_INVERTED) begin : g_bad initial $fatal(1, "FDSE: inverted clock"); end endgenerate
endmodule
module SRL16E #(parameter [15:0] INIT = 0, parameter [0:0] IS_CLK_INVERTED = 0) (output Q, input A0, A1, A2, A3, CE, CLK, D);
    reg [15:0] r = INIT;
    assign Q = r[{A3, A2, A1, A0}];
    always @(posedge CLK) if (CE) r <= {r[14:0], D};
    generate if (IS_CLK_INVERTED) begin : g_bad initial $fatal(1, "SRL16E: inverted clock"); end endgenerate
endmodule

// LUTRAM: asynchronous read, write at the last port's address
module RAM32X1D #(parameter [31:0] INIT = 0, parameter [0:0] IS_WCLK_INVERTED = 0) (
    output DPO, SPO, input A0, A1, A2, A3, A4, D, DPRA0, DPRA1, DPRA2, DPRA3, DPRA4, WCLK, WE);
    reg [31:0] m = INIT;
    wire [4:0] a = {A4, A3, A2, A1, A0};
    assign SPO = m[a];
    assign DPO = m[{DPRA4, DPRA3, DPRA2, DPRA1, DPRA0}];
    always @(posedge WCLK) if (WE) m[a] <= D;
endmodule
`define KM_LR2(P) \
    reg [1:0] m``P [0:31]; assign DO``P = m``P[ADDR``P]; \
    initial for (int i = 0; i < 32; i++) m``P[i] = INIT_``P[2*i +: 2]; \
    always @(posedge WCLK) if (WE) m``P[wa] <= DI``P;
module RAM32M #(parameter [63:0] INIT_A = 0, INIT_B = 0, INIT_C = 0, INIT_D = 0, parameter [0:0] IS_WCLK_INVERTED = 0) (
    output [1:0] DOA, DOB, DOC, DOD, input [4:0] ADDRA, ADDRB, ADDRC, ADDRD, input [1:0] DIA, DIB, DIC, DID, input WCLK, WE);
    wire [4:0] wa = ADDRD;
    `KM_LR2(A) `KM_LR2(B) `KM_LR2(C) `KM_LR2(D)
endmodule
module RAM32M16 #(parameter [63:0] INIT_A = 0, INIT_B = 0, INIT_C = 0, INIT_D = 0, INIT_E = 0, INIT_F = 0, INIT_G = 0, INIT_H = 0,
                  parameter [0:0] IS_WCLK_INVERTED = 0) (
    output [1:0] DOA, DOB, DOC, DOD, DOE, DOF, DOG, DOH, input [4:0] ADDRA, ADDRB, ADDRC, ADDRD, ADDRE, ADDRF, ADDRG, ADDRH,
    input [1:0] DIA, DIB, DIC, DID, DIE, DIF, DIG, DIH, input WCLK, WE);
    wire [4:0] wa = ADDRH;
    `KM_LR2(A) `KM_LR2(B) `KM_LR2(C) `KM_LR2(D) `KM_LR2(E) `KM_LR2(F) `KM_LR2(G) `KM_LR2(H)
endmodule
`define KM_LR1(P) \
    reg [63:0] m``P = INIT_``P; assign DO``P = m``P[ADDR``P]; \
    always @(posedge WCLK) if (WE) m``P[wa] <= DI``P;
module RAM64M #(parameter [63:0] INIT_A = 0, INIT_B = 0, INIT_C = 0, INIT_D = 0, parameter [0:0] IS_WCLK_INVERTED = 0) (
    output DOA, DOB, DOC, DOD, input [5:0] ADDRA, ADDRB, ADDRC, ADDRD, input DIA, DIB, DIC, DID, WCLK, WE);
    wire [5:0] wa = ADDRD;
    `KM_LR1(A) `KM_LR1(B) `KM_LR1(C) `KM_LR1(D)
endmodule
module RAM64M8 #(parameter [63:0] INIT_A = 0, INIT_B = 0, INIT_C = 0, INIT_D = 0, INIT_E = 0, INIT_F = 0, INIT_G = 0, INIT_H = 0,
                 parameter [0:0] IS_WCLK_INVERTED = 0) (
    output DOA, DOB, DOC, DOD, DOE, DOF, DOG, DOH, input [5:0] ADDRA, ADDRB, ADDRC, ADDRD, ADDRE, ADDRF, ADDRG, ADDRH,
    input DIA, DIB, DIC, DID, DIE, DIF, DIG, DIH, WCLK, WE);
    wire [5:0] wa = ADDRH;
    `KM_LR1(A) `KM_LR1(B) `KM_LR1(C) `KM_LR1(D) `KM_LR1(E) `KM_LR1(F) `KM_LR1(G) `KM_LR1(H)
endmodule


// DSP48E2: M = A[26:0] x B[17:0] signed; P = Z + X + Y (ALUMODE 0) or Z - X - Y (ALUMODE 3); X:Y = M or X = A:B, Z = 0, PCIN, P, C,
// PCIN >> 17 or P >> 17. No pre-adder, no carry in, no resets, no A or B cascade.
module DSP48E2 #(
    parameter integer ACASCREG = 1, ADREG = 1, ALUMODEREG = 1, AREG = 1, BCASCREG = 1, BREG = 1, CARRYINREG = 1, CARRYINSELREG = 1,
                      CREG = 1, DREG = 1, INMODEREG = 1, MREG = 1, OPMODEREG = 1, PREG = 1,
    parameter AMULTSEL = "A", AUTORESET_PATDET = "NO_RESET", AUTORESET_PRIORITY = "RESET", A_INPUT = "DIRECT", BMULTSEL = "B",
              B_INPUT = "DIRECT", PREADDINSEL = "A", SEL_MASK = "MASK", SEL_PATTERN = "PATTERN", USE_MULT = "MULTIPLY",
              USE_PATTERN_DETECT = "NO_PATDET", USE_SIMD = "ONE48", USE_WIDEXOR = "FALSE", XORSIMD = "XOR24_48_96",
    parameter [47:0] MASK = 48'h3FFFFFFFFFFF, PATTERN = 48'h0, RND = 48'h0
) (
    output [29:0] ACOUT, output [17:0] BCOUT, output CARRYCASCOUT, output [3:0] CARRYOUT, output MULTSIGNOUT, OVERFLOW, output [47:0] P,
    output PATTERNBDETECT, PATTERNDETECT, output [47:0] PCOUT, output UNDERFLOW, output [7:0] XOROUT,
    input [29:0] A, ACIN, input [3:0] ALUMODE, input [17:0] B, BCIN, input [47:0] C, input CARRYCASCIN, CARRYIN, input [2:0] CARRYINSEL,
    input CEA1, CEA2, CEAD, CEALUMODE, CEB1, CEB2, CEC, CECARRYIN, CECTRL, CED, CEINMODE, CEM, CEP, CLK, input [26:0] D,
    input [4:0] INMODE, input MULTSIGNIN, input [8:0] OPMODE, input [47:0] PCIN,
    input RSTA, RSTALLCARRYIN, RSTALUMODE, RSTB, RSTC, RSTCTRL, RSTD, RSTINMODE, RSTM, RSTP);
    `KM_BAD(ALUMODEREG != 0 || CARRYINREG != 0 || CARRYINSELREG != 0 || INMODEREG != 0 || OPMODEREG != 0 || AMULTSEL != "A" || BMULTSEL != "B"
            || A_INPUT != "DIRECT" || B_INPUT != "DIRECT" || USE_SIMD != "ONE48" || USE_PATTERN_DETECT != "NO_PATDET" || USE_WIDEXOR != "FALSE"
            || AREG > 2 || BREG > 2)
    reg [29:0] a1 = 0, a2 = 0;
    reg [17:0] b1 = 0, b2 = 0;
    reg [47:0] c1 = 0, p1 = 0;
    reg signed [44:0] m1 = 0;
    wire [29:0] a = AREG == 0 ? A : a2;
    wire [17:0] b = BREG == 0 ? B : b2;
    wire [47:0] c = CREG == 0 ? C : c1;
    wire signed [44:0] m0 = $signed(a[26:0]) * $signed(b);
    wire signed [44:0] m = MREG == 0 ? m0 : m1;
    wire useab = OPMODE[3:0] == 4'b0011;
    wire [47:0] xy = OPMODE[3:0] == 4'b0101 ? {{3{m[44]}}, m} : useab ? {a, b} : 48'd0;
    reg  [47:0] z;
    always @(*) case (OPMODE[6:4])
        3'd0: z = 48'd0;
        3'd1: z = PCIN;
        3'd2: z = p1;
        3'd3: z = c;
        3'd5: z = {{17{PCIN[47]}}, PCIN[47:17]};
        3'd6: z = {{17{p1[47]}}, p1[47:17]};
        default: z = 48'd0;
    endcase
    wire [47:0] s = ALUMODE == 4'b0000 ? z + xy : z - xy;
    assign P = PREG == 0 ? s : p1;
    assign PCOUT = P;
    assign {ACOUT, BCOUT, CARRYCASCOUT, CARRYOUT, MULTSIGNOUT, OVERFLOW, PATTERNBDETECT, PATTERNDETECT, UNDERFLOW, XOROUT} = '0;
    always @(posedge CLK) begin
        if (CEA1) a1 <= A;
        if (CEA2) a2 <= AREG == 2 ? a1 : A;
        if (CEB1) b1 <= B;
        if (CEB2) b2 <= BREG == 2 ? b1 : B;
        if (CEC) c1 <= C;
        if (CEM) m1 <= m0;
        if (CEP) p1 <= s;
    end
    // the control inputs are constants in a kmer netlist: checked once, after the constants have settled
    initial begin
        #1;
        if ((ALUMODE != 4'b0000 && ALUMODE != 4'b0011) || CARRYIN || CARRYINSEL != 0 || INMODE != 0 || OPMODE[8:7] != 0 || OPMODE[6:4] == 4 || OPMODE[6:4] == 7
            || !(OPMODE[3:0] == 4'b0101 || useab || OPMODE[3:0] == 0) || RSTA || RSTB || RSTC || RSTM || RSTP
            || (OPMODE[3:0] == 4'b0101) != (USE_MULT == "MULTIPLY")) $fatal(1, "prims_vl: %m: DSP control inputs that are not modelled");
    end
endmodule

// block RAM, common clock, no output register, no reset. AW address bits, NB bytes of 8 + 1 bits a word.
//   port A reads (and writes when AWR) READ_FIRST; port B writes (and reads when BRD) READ_FIRST or WRITE_FIRST.
module km_bram #(parameter AW = 9, NB = 8, BWF = 0) (
    input clk, ena, enb, input [AW-1:0] aa, ab, input [NB-1:0] wa, wb, input [9*NB-1:0] da, db, output reg [9*NB-1:0] qa, qb);
    reg [9*NB-1:0] m [0:(1<<AW)-1];
    initial begin qa = 0; qb = 0; for (int i = 0; i < 1 << AW; i++) m[i] = 0; end
    function automatic [9*NB-1:0] mrg(input [9*NB-1:0] o, n, input [NB-1:0] w);
        for (int i = 0; i < NB; i++) mrg[9*i +: 9] = w[i] ? n[9*i +: 9] : o[9*i +: 9];
    endfunction
    wire hit = ena && enb && aa == ab;
    always @(posedge clk) begin
        if (ena) qa <= hit && BWF != 0 && wb != 0 ? ~m[aa] : m[aa];
        if (enb) qb <= BWF != 0 ? mrg(m[ab], db, wb) : m[ab];
        if (ena && wa != 0) m[aa] <= mrg(m[aa], da, wa);
        if (enb && wb != 0) m[ab] <= hit && wa != 0 ? ~mrg(m[ab], db, wb) : mrg(m[ab], db, wb);
    end
endmodule

`define KM_BRAM_PARAMS(W) \
    parameter CASCADE_ORDER_A = "NONE", CASCADE_ORDER_B = "NONE", CLOCK_DOMAINS = "INDEPENDENT", ENADDRENA = "FALSE", ENADDRENB = "FALSE", \
              INIT_FILE = "NONE", RDADDRCHANGEA = "FALSE", RDADDRCHANGEB = "FALSE", RSTREG_PRIORITY_A = "RSTREG", RSTREG_PRIORITY_B = "RSTREG", \
              SIM_COLLISION_CHECK = "ALL", SLEEP_ASYNC = "FALSE", WRITE_MODE_A = "NO_CHANGE", WRITE_MODE_B = "NO_CHANGE", \
    parameter integer DOA_REG = 1, DOB_REG = 1, READ_WIDTH_A = 0, READ_WIDTH_B = 0, WRITE_WIDTH_A = 0, WRITE_WIDTH_B = 0, \
    parameter [W-1:0] INIT_A = 0, INIT_B = 0, SRVAL_A = 0, SRVAL_B = 0
`define KM_BRAM_BAD (CASCADE_ORDER_A != "NONE" || CASCADE_ORDER_B != "NONE" || CLOCK_DOMAINS != "COMMON" || DOA_REG != 0 || DOB_REG != 0 \
    || ENADDRENA != "FALSE" || ENADDRENB != "FALSE" || INIT_FILE != "NONE" || RDADDRCHANGEA != "FALSE" || RDADDRCHANGEB != "FALSE" \
    || INIT_A != 0 || INIT_B != 0 || WRITE_MODE_A != "READ_FIRST" || !(WRITE_MODE_B == "READ_FIRST" || WRITE_MODE_B == "WRITE_FIRST"))

module RAMB36E2 #(`KM_BRAM_PARAMS(36), parameter EN_ECC_PIPE = "FALSE", EN_ECC_READ = "FALSE", EN_ECC_WRITE = "FALSE") (
    output [31:0] CASDOUTA, CASDOUTB, output [3:0] CASDOUTPA, CASDOUTPB, output CASOUTDBITERR, CASOUTSBITERR, DBITERR,
    output [31:0] DOUTADOUT, DOUTBDOUT, output [3:0] DOUTPADOUTP, DOUTPBDOUTP, output [7:0] ECCPARITY, output [8:0] RDADDRECC, output SBITERR,
    input [14:0] ADDRARDADDR, ADDRBWRADDR, input ADDRENA, ADDRENB, CASDIMUXA, CASDIMUXB, input [31:0] CASDINA, CASDINB, input [3:0] CASDINPA, CASDINPB,
    input CASDOMUXA, CASDOMUXB, CASDOMUXEN_A, CASDOMUXEN_B, CASINDBITERR, CASINSBITERR, CASOREGIMUXA, CASOREGIMUXB, CASOREGIMUXEN_A, CASOREGIMUXEN_B,
    CLKARDCLK, CLKBWRCLK, input [31:0] DINADIN, DINBDIN, input [3:0] DINPADINP, DINPBDINP, input ECCPIPECE, ENARDEN, ENBWREN, INJECTDBITERR, INJECTSBITERR,
    REGCEAREGCE, REGCEB, RSTRAMARSTRAM, RSTRAMB, RSTREGARSTREG, RSTREGB, SLEEP, input [3:0] WEA, input [7:0] WEBWE);
    localparam SDP = READ_WIDTH_A == 72;
    `KM_BAD(`KM_BRAM_BAD || EN_ECC_READ != "FALSE" || EN_ECC_WRITE != "FALSE"
            || !((READ_WIDTH_A == 72 && WRITE_WIDTH_B == 72 && READ_WIDTH_B == 0 && WRITE_WIDTH_A == 0 && WRITE_MODE_B == "READ_FIRST")
                 || (READ_WIDTH_A == 36 && WRITE_WIDTH_B == 36 && (READ_WIDTH_B == 36 || READ_WIDTH_B == 0) && (WRITE_WIDTH_A == 36 || WRITE_WIDTH_A == 0))))
    assign {CASDOUTA, CASDOUTB, CASDOUTPA, CASDOUTPB, CASOUTDBITERR, CASOUTSBITERR, DBITERR, ECCPARITY, RDADDRECC, SBITERR} = '0;
    function automatic [35:0] in9(input [31:0] d, input [3:0] p);
        for (int i = 0; i < 4; i++) in9[9*i +: 9] = {p[i], d[8*i +: 8]};
    endfunction
    function automatic [31:0] dt(input [35:0] w); for (int i = 0; i < 4; i++) dt[8*i +: 8] = w[9*i +: 8]; endfunction
    function automatic [3:0] pt(input [35:0] w); for (int i = 0; i < 4; i++) pt[i] = w[9*i + 8]; endfunction
    generate if (SDP) begin : g_s
        wire [71:0] q;
        wire [71:0] nc;
        km_bram #(.AW(9), .NB(8), .BWF(0)) u (.clk(CLKARDCLK), .ena(ENARDEN), .enb(ENBWREN), .aa(ADDRARDADDR[14:6]), .ab(ADDRBWRADDR[14:6]),
            .wa(8'd0), .wb(WEBWE), .da(72'd0), .db({in9(DINBDIN, DINPBDINP), in9(DINADIN, DINPADINP)}), .qa(q), .qb(nc));
        assign DOUTADOUT = dt(q[35:0]);
        assign DOUTPADOUTP = pt(q[35:0]);
        assign DOUTBDOUT = dt(q[71:36]);
        assign DOUTPBDOUTP = pt(q[71:36]);
    end else begin : g_t
        wire [35:0] qa, qb;
        km_bram #(.AW(10), .NB(4), .BWF(WRITE_MODE_B == "WRITE_FIRST")) u (.clk(CLKARDCLK), .ena(ENARDEN), .enb(ENBWREN), .aa(ADDRARDADDR[14:5]),
            .ab(ADDRBWRADDR[14:5]), .wa(WRITE_WIDTH_A == 0 ? 4'd0 : WEA), .wb(WEBWE[3:0]), .da(in9(DINADIN, DINPADINP)), .db(in9(DINBDIN, DINPBDINP)), .qa(qa), .qb(qb));
        assign DOUTADOUT = dt(qa);
        assign DOUTPADOUTP = pt(qa);
        assign DOUTBDOUT = READ_WIDTH_B == 0 ? 32'd0 : dt(qb);
        assign DOUTPBDOUTP = READ_WIDTH_B == 0 ? 4'd0 : pt(qb);
    end endgenerate
    always @(posedge CLKARDCLK) if (RSTRAMARSTRAM || RSTRAMB || SLEEP) $fatal(1, "prims_vl: %m: a block RAM reset");
endmodule

module RAMB18E2 #(`KM_BRAM_PARAMS(18)) (
    output [15:0] CASDOUTA, CASDOUTB, output [1:0] CASDOUTPA, CASDOUTPB, output [15:0] DOUTADOUT, DOUTBDOUT, output [1:0] DOUTPADOUTP, DOUTPBDOUTP,
    input [13:0] ADDRARDADDR, ADDRBWRADDR, input ADDRENA, ADDRENB, CASDIMUXA, CASDIMUXB, input [15:0] CASDINA, CASDINB, input [1:0] CASDINPA, CASDINPB,
    input CASDOMUXA, CASDOMUXB, CASDOMUXEN_A, CASDOMUXEN_B, CASOREGIMUXA, CASOREGIMUXB, CASOREGIMUXEN_A, CASOREGIMUXEN_B, CLKARDCLK, CLKBWRCLK,
    input [15:0] DINADIN, DINBDIN, input [1:0] DINPADINP, DINPBDINP, input ENARDEN, ENBWREN, REGCEAREGCE, REGCEB, RSTRAMARSTRAM, RSTRAMB,
    RSTREGARSTREG, RSTREGB, SLEEP, input [1:0] WEA, input [3:0] WEBWE);
    localparam SDP = READ_WIDTH_A == 36;
    `KM_BAD(`KM_BRAM_BAD
            || !((READ_WIDTH_A == 36 && WRITE_WIDTH_B == 36 && READ_WIDTH_B == 0 && WRITE_WIDTH_A == 0 && WRITE_MODE_B == "READ_FIRST")
                 || (READ_WIDTH_A == 18 && WRITE_WIDTH_B == 18 && (READ_WIDTH_B == 18 || READ_WIDTH_B == 0) && (WRITE_WIDTH_A == 18 || WRITE_WIDTH_A == 0))))
    assign {CASDOUTA, CASDOUTB, CASDOUTPA, CASDOUTPB} = '0;
    wire [17:0] dia = {DINPADINP[1], DINADIN[15:8], DINPADINP[0], DINADIN[7:0]};
    wire [17:0] dib = {DINPBDINP[1], DINBDIN[15:8], DINPBDINP[0], DINBDIN[7:0]};
    generate if (SDP) begin : g_s
        wire [35:0] q, nc;
        km_bram #(.AW(9), .NB(4), .BWF(0)) u (.clk(CLKARDCLK), .ena(ENARDEN), .enb(ENBWREN), .aa(ADDRARDADDR[13:5]), .ab(ADDRBWRADDR[13:5]),
            .wa(4'd0), .wb(WEBWE), .da(36'd0), .db({dib, dia}), .qa(q), .qb(nc));
        assign {DOUTPADOUTP[1], DOUTADOUT[15:8], DOUTPADOUTP[0], DOUTADOUT[7:0]} = q[17:0];
        assign {DOUTPBDOUTP[1], DOUTBDOUT[15:8], DOUTPBDOUTP[0], DOUTBDOUT[7:0]} = q[35:18];
    end else begin : g_t
        wire [17:0] qa, qb;
        km_bram #(.AW(10), .NB(2), .BWF(WRITE_MODE_B == "WRITE_FIRST")) u (.clk(CLKARDCLK), .ena(ENARDEN), .enb(ENBWREN), .aa(ADDRARDADDR[13:4]),
            .ab(ADDRBWRADDR[13:4]), .wa(WRITE_WIDTH_A == 0 ? 2'd0 : WEA), .wb(WEBWE[1:0]), .da(dia), .db(dib), .qa(qa), .qb(qb));
        assign {DOUTPADOUTP[1], DOUTADOUT[15:8], DOUTPADOUTP[0], DOUTADOUT[7:0]} = qa;
        assign {DOUTPBDOUTP[1], DOUTBDOUT[15:8], DOUTPBDOUTP[0], DOUTBDOUT[7:0]} = READ_WIDTH_B == 0 ? 18'd0 : qb;
    end endgenerate
    always @(posedge CLKARDCLK) if (RSTRAMARSTRAM || RSTRAMB || SLEEP) $fatal(1, "prims_vl: %m: a block RAM reset");
endmodule

// one port of an URAM288 as seen by its data output: own access or the cascade's, held between accesses
module km_uram_out #(parameter ORDER = "NONE", OREG = "FALSE") (
    input clk, rd, casrd, input [71:0] lat, casd, output [71:0] d, output rdacc);      // rd: a read is taken at this edge; lat: the array's output
    reg r1 = 0, acc = 0, en = 0, selr = 0;
    reg [71:0] o = 0;
    wire cas = ORDER == "MIDDLE" || ORDER == "LAST";
    wire sel = (casrd || acc) ? ~acc : ~selr;
    wire [71:0] own = !en ? 72'd0 : OREG == "TRUE" ? o : lat;
    assign d = cas && sel ? casd : own;
    assign rdacc = cas && sel ? casrd : acc;
    reg hv = 0;                                              // the array was read at the last edge
    always @(posedge clk) begin
        r1 <= rd;
        acc <= OREG == "TRUE" ? r1 : rd;
        hv <= rd;
        if (OREG == "TRUE" ? hv : rd) en <= 1'b1;
        selr <= ~sel;
        o <= lat;
    end
endmodule
module URAM288 #(
    parameter integer AUTO_SLEEP_LATENCY = 8, AVG_CONS_INACTIVE_CYCLES = 10, NUM_UNIQUE_SELF_ADDR_A = 1, NUM_UNIQUE_SELF_ADDR_B = 1, NUM_URAM_IN_MATRIX = 1,
    parameter BWE_MODE_A = "PARITY_INTERLEAVED", BWE_MODE_B = "PARITY_INTERLEAVED", CASCADE_ORDER_A = "NONE", CASCADE_ORDER_B = "NONE",
              EN_AUTO_SLEEP_MODE = "FALSE", EN_ECC_RD_A = "FALSE", EN_ECC_RD_B = "FALSE", EN_ECC_WR_A = "FALSE", EN_ECC_WR_B = "FALSE",
              IREG_PRE_A = "FALSE", IREG_PRE_B = "FALSE", OREG_A = "FALSE", OREG_B = "FALSE", OREG_ECC_A = "FALSE", OREG_ECC_B = "FALSE",
              REG_CAS_A = "FALSE", REG_CAS_B = "FALSE", RST_MODE_A = "SYNC", RST_MODE_B = "SYNC", USE_EXT_CE_A = "FALSE", USE_EXT_CE_B = "FALSE",
              MATRIX_ID = "NONE",
    parameter [0:0] IS_CLK_INVERTED = 0, IS_EN_A_INVERTED = 0, IS_EN_B_INVERTED = 0, IS_RDB_WR_A_INVERTED = 0, IS_RDB_WR_B_INVERTED = 0,
                    IS_RST_A_INVERTED = 0, IS_RST_B_INVERTED = 0,
    parameter [10:0] SELF_ADDR_A = 0, SELF_ADDR_B = 0, SELF_MASK_A = 11'h7FF, SELF_MASK_B = 11'h7FF
) (
    output [22:0] CAS_OUT_ADDR_A, CAS_OUT_ADDR_B, output [8:0] CAS_OUT_BWE_A, CAS_OUT_BWE_B, output CAS_OUT_DBITERR_A, CAS_OUT_DBITERR_B,
    output [71:0] CAS_OUT_DIN_A, CAS_OUT_DIN_B, CAS_OUT_DOUT_A, CAS_OUT_DOUT_B, output CAS_OUT_EN_A, CAS_OUT_EN_B, CAS_OUT_RDACCESS_A, CAS_OUT_RDACCESS_B,
    CAS_OUT_RDB_WR_A, CAS_OUT_RDB_WR_B, CAS_OUT_SBITERR_A, CAS_OUT_SBITERR_B, DBITERR_A, DBITERR_B, output [71:0] DOUT_A, DOUT_B,
    output RDACCESS_A, RDACCESS_B, SBITERR_A, SBITERR_B,
    input [22:0] ADDR_A, ADDR_B, input [8:0] BWE_A, BWE_B, input [22:0] CAS_IN_ADDR_A, CAS_IN_ADDR_B, input [8:0] CAS_IN_BWE_A, CAS_IN_BWE_B,
    input CAS_IN_DBITERR_A, CAS_IN_DBITERR_B, input [71:0] CAS_IN_DIN_A, CAS_IN_DIN_B, CAS_IN_DOUT_A, CAS_IN_DOUT_B, input CAS_IN_EN_A, CAS_IN_EN_B,
    CAS_IN_RDACCESS_A, CAS_IN_RDACCESS_B, CAS_IN_RDB_WR_A, CAS_IN_RDB_WR_B, CAS_IN_SBITERR_A, CAS_IN_SBITERR_B, CLK, input [71:0] DIN_A, DIN_B,
    input EN_A, EN_B, INJECT_DBITERR_A, INJECT_DBITERR_B, INJECT_SBITERR_A, INJECT_SBITERR_B, OREG_CE_A, OREG_CE_B, OREG_ECC_CE_A, OREG_ECC_CE_B,
    RDB_WR_A, RDB_WR_B, RST_A, RST_B, SLEEP);
    `KM_BAD(EN_AUTO_SLEEP_MODE != "FALSE" || EN_ECC_RD_A != "FALSE" || EN_ECC_RD_B != "FALSE" || EN_ECC_WR_A != "FALSE" || EN_ECC_WR_B != "FALSE"
            || IREG_PRE_A != "FALSE" || IREG_PRE_B != "FALSE" || OREG_ECC_A != "FALSE" || OREG_ECC_B != "FALSE" || REG_CAS_A != "FALSE"
            || REG_CAS_B != "FALSE" || USE_EXT_CE_A != "FALSE" || USE_EXT_CE_B != "FALSE" || IS_CLK_INVERTED || IS_EN_A_INVERTED || IS_EN_B_INVERTED
            || IS_RDB_WR_A_INVERTED || IS_RDB_WR_B_INVERTED || IS_RST_A_INVERTED || IS_RST_B_INVERTED)
    localparam CA = CASCADE_ORDER_A == "MIDDLE" || CASCADE_ORDER_A == "LAST";
    localparam CB = CASCADE_ORDER_B == "MIDDLE" || CASCADE_ORDER_B == "LAST";
    function automatic [71:0] bwx(input [8:0] w, input ind);
        for (int i = 0; i < 8; i++) begin bwx[8*i +: 8] = {8{w[i]}}; bwx[64+i] = ind ? w[8] : w[i]; end
    endfunction
    wire [22:0] aa = CA ? CAS_IN_ADDR_A : ADDR_A, ab = CB ? CAS_IN_ADDR_B : ADDR_B;
    wire [8:0]  wa = CA ? CAS_IN_BWE_A : BWE_A, wb = CB ? CAS_IN_BWE_B : BWE_B;
    wire [71:0] da = CA ? CAS_IN_DIN_A : DIN_A, db = CB ? CAS_IN_DIN_B : DIN_B;
    wire        ea = CA ? CAS_IN_EN_A : EN_A, eb = CB ? CAS_IN_EN_B : EN_B;
    wire        ra = CA ? CAS_IN_RDB_WR_A : RDB_WR_A, rb = CB ? CAS_IN_RDB_WR_B : RDB_WR_B;
    assign CAS_OUT_ADDR_A = aa, CAS_OUT_ADDR_B = ab, CAS_OUT_BWE_A = wa, CAS_OUT_BWE_B = wb, CAS_OUT_DIN_A = da, CAS_OUT_DIN_B = db;
    assign CAS_OUT_EN_A = ea, CAS_OUT_EN_B = eb, CAS_OUT_RDB_WR_A = ra, CAS_OUT_RDB_WR_B = rb;
    assign {CAS_OUT_DBITERR_A, CAS_OUT_DBITERR_B, CAS_OUT_SBITERR_A, CAS_OUT_SBITERR_B, DBITERR_A, DBITERR_B, SBITERR_A, SBITERR_B} = '0;
    wire ca = ea && &(~(aa[22:12] ^ SELF_ADDR_A) | SELF_MASK_A);
    wire cb = eb && &(~(ab[22:12] ^ SELF_ADDR_B) | SELF_MASK_B);
    reg [71:0] m [0:4095];
    reg [71:0] qa = 0, qb = 0;
    initial for (int i = 0; i < 4096; i++) m[i] = 0;
    wire [71:0] ma = bwx(wa, BWE_MODE_A == "PARITY_INDEPENDENT"), mb = bwx(wb, BWE_MODE_B == "PARITY_INDEPENDENT");
    wire same = ca && cb && ra && aa[11:0] == ab[11:0];      // port A's access comes first, then port B's
    wire [71:0] oa = m[aa[11:0]], ob = m[ab[11:0]];
    wire [71:0] na = (da & ma) | (oa & ~ma);
    wire [71:0] vb = same ? na : ob;
    always @(posedge CLK) begin
        if (ca && ra) m[aa[11:0]] <= na;
        if (cb && rb) m[ab[11:0]] <= (db & mb) | (vb & ~mb);
        if (ca && !ra) qa <= oa;
        if (cb && !rb) qb <= vb;
        if (RST_A || RST_B || SLEEP) $fatal(1, "prims_vl: %m: an URAM reset or sleep");
    end
    km_uram_out #(.ORDER(CASCADE_ORDER_A), .OREG(OREG_A)) u_a (.clk(CLK), .rd(ca && !ra), .casrd(CAS_IN_RDACCESS_A), .lat(qa), .casd(CAS_IN_DOUT_A), .d(DOUT_A), .rdacc(RDACCESS_A));
    km_uram_out #(.ORDER(CASCADE_ORDER_B), .OREG(OREG_B)) u_b (.clk(CLK), .rd(cb && !rb), .casrd(CAS_IN_RDACCESS_B), .lat(qb), .casd(CAS_IN_DOUT_B), .d(DOUT_B), .rdacc(RDACCESS_B));
    assign CAS_OUT_DOUT_A = DOUT_A, CAS_OUT_DOUT_B = DOUT_B, CAS_OUT_RDACCESS_A = RDACCESS_A, CAS_OUT_RDACCESS_B = RDACCESS_B;
endmodule
