# SPDX-License-Identifier: Apache-2.0
# Provenance: derived 2026-12-21 from cores/hbm_sweep/synth/scripts/create_project.tcl (the lab's own code; the shell of
#   its build002, proven on silicon). Kept: project and constraint import, refclk buffer, XDMA, the four MIGs with every
#   value and readback assertion, resets, port renames, segment assertions, DEPTHS / SMC_CFG records. Changed for kmer:
#   kmer_0 (km_top_ipi) and kbuf_0 (km_buf_ipi) replace csr_opus and the hsports; host_smc 1:5 on axi_aclk; each smc_ch<c>
#   crosses axi_aclk -> ui_clk itself (2 clocks); register slices; soft pblock; DDR4 is dqterm with DM_DBI_RD only (no
#   variant argument, no rdvref code).
#
# create_project.tcl: the kmer design on the PCIe card (`CARD0`, BCU-1525)
#   xdma_0/M_AXI - host_smc - M00..M03 - smc_ch<c>/S00      M04 - kbuf_0/s_axi
#   kmer_0/m<c> - rs_ch<c> ------------- smc_ch<c>/S01 - M00 (ui_clk) - ddr4_<c>
#   xdma_0/M_AXI_LITE - axil_smc - kmer_0/s_axil, kbuf_0/s_axil
#   kbuf_0/o - rs_in - kmer_0/s_axis        kmer_0/m_axis - rs_out - kbuf_0/i        kmer_0/eng_aborting - kbuf_0
#
# Usage: [KM_SLR=SLR0|SLR2] [KM_STUB=1] vivado -mode batch -source create_project.tcl -tclargs <out_dir> <version_hex8>
#   RTL and km_*.xdc are read from <out_dir>/inputs, the snapshot launch_build.sh makes (CREATE_ONLY=1 stops after this script)
#   KM_STUB=1: port stubs for km_top / km_buf; checks the block design only, build.tcl refuses the project
#
# Address map: xdma_0/M_AXI ddr4_<c> at c x 4 GiB, kbuf_0 at 0x4_0000_0000 (4 MiB); M_AXI_LITE kmer_0 at 0x00000 (64 KiB),
#   kbuf_0 at 0x10000 (4 KiB); kmer_0/m<c> sees ddr4_<c> at 0 (4 GiB) and nothing else.

# ---------------- the one SmartConnect ID setting ----------------
# NUM_READ_THREADS declared on kmer_0/m0..m3. 1 = single-ordered: every read of a port returns in order, the 64 context IDs are
# stored and restored by the SmartConnect. Ruling G2-6: evidence/gate2/smc_threads/ decides the value; change it here only.
set KmReadThreads 1

if {[llength $argv] != 2} { puts "FATAL: need <out_dir> <version_hex8>"; exit 1 }
set OutDir   [file normalize [lindex $argv 0]]
set BuildVer [lindex $argv 1]
if {![regexp {^[0-9a-fA-F]{8}$} $BuildVer]} { puts "FATAL: version_hex8 '$BuildVer' is not 8 hex digits"; exit 1 }
if {[version -short] ne "2024.2"} { puts "FATAL: this script expects Vivado 2024.2, got [version -short]"; exit 1 }

proc must {script} {
    if {[catch {uplevel 1 $script} err]} { puts "FATAL: $err"; exit 1 }
    return $err
}
# set CONFIG properties on a BD object and assert each readback: set_property only WARNS for an unknown CONFIG name
proc want_prop {obj param want what} {
    set got [get_property $param $obj]
    if {$got ne $want} { puts "FATAL: $what $param = '$got', wanted '$want'"; exit 1 }
}
proc cfg {cell args} {
    set l {}
    foreach {k v} $args { lappend l CONFIG.$k $v }
    must {set_property -dict $l [get_bd_cells $cell]}
    foreach {k v} $l { want_prop [get_bd_cells $cell] $k $v $cell }
}
proc ip {name vlnv args} {
    must {create_bd_cell -type ip -vlnv xilinx.com:ip:$vlnv $name}
    if {[llength $args]} { cfg $name {*}$args }
}
proc net {src args} { foreach d $args { must {connect_bd_net [get_bd_pins $src] [get_bd_pins $d]} } }
proc bus {a b} { must {connect_bd_intf_net [get_bd_intf_pins $a] [get_bd_intf_pins $b]} }

set ::KM_CHECKS_LIB 1
must {source -notrace [file join [file dirname [file normalize [info script]]] postimpl_checks.tcl]}
set Slr      [must {km_slr}]
set ShellDir [file normalize $::km_core/common/bcu1525_shell]
set BoardDir $ShellDir/synth/board_files
puts "KM_SLR: $Slr"
puts "KM_READ_THREADS: $KmReadThreads"

set_param general.maxThreads 8
must {create_project kmer $OutDir/proj -part xcvu9p-fsgd2104-2L-e}

# ---------------- constraints ----------------
# board files: GPL-2.0, fetched, git-ignored
foreach x {BLS4G4D240FSB.csv BCU1525_DIMM0.xdc BCU1525_DIMM1.xdc BCU1525_DIMM2.xdc BCU1525_DIMM3.xdc} {
    if {![file exists $BoardDir/$x]} { puts "FATAL: $BoardDir/$x missing: run common/bcu1525_shell/synth/fetch_board_files.sh first"; exit 1 }
}
must {import_files -norecurse $BoardDir/BLS4G4D240FSB.csv}
# only the stub project (never built) reads the live tree
set Inputs $OutDir/inputs
if {![km_stub] && ![file exists $Inputs/rtl.sha256]} { puts "FATAL: $Inputs/rtl.sha256 missing: launch_build.sh makes the snapshot this script reads"; exit 1 }
set CC [expr {[km_stub] ? "$::km_core/synth/constraints" : $Inputs}]
foreach x [list $BoardDir/BCU1525_DIMM0.xdc $BoardDir/BCU1525_DIMM1.xdc $BoardDir/BCU1525_DIMM2.xdc $BoardDir/BCU1525_DIMM3.xdc \
                $ShellDir/synth/constraints/opus_pcie_clk.xdc $CC/km_shell_cdc.xdc $CC/km_floorplan.xdc $CC/km_dq_term.xdc] {
    if {![file exists $x]} { puts "FATAL: constraint file $x missing"; exit 1 }
    must {import_files -fileset constrs_1 -norecurse $x}
}
set fp [get_files -of_objects [get_filesets constrs_1] */km_floorplan.xdc]
must {set_property USED_IN_SYNTHESIS false $fp}
set txt [must {km_floorplan_text [km_read $fp] $Slr}]
set fh [open $fp w]; puts -nonewline $fh $txt; close $fh
must {km_constrs_assert}

# ---------------- RTL ----------------
lassign [must {km_sources [expr {[km_stub] ? "" : $Inputs}]}] SvFiles Wrappers
foreach f $SvFiles {
    must {add_files -norecurse $f}
    must {set_property file_type SystemVerilog [get_files $f]}
}
foreach f $Wrappers { must {add_files -norecurse $f} }
foreach f [concat $SvFiles $Wrappers] {
    if {[llength [get_files -quiet $f]] != 1} { puts "FATAL: source $f not in project"; exit 1 }
}
puts "RTL_SOURCES: [llength $SvFiles] SystemVerilog + [llength $Wrappers] wrappers[expr {[km_stub] ? { (KM_STUB: port stubs, not buildable)} : {}}]"
if {![km_stub]} { must {km_rtl_assert $Inputs} }
set_property XPM_LIBRARIES {XPM_CDC XPM_FIFO XPM_MEMORY} [current_project]

must {create_bd_design "bd"}

# ---------------- PCIe refclk buffer + XDMA (memory-mapped, 1 + 1 channels) ----------------
ip refclk_buf util_ds_buf:2.2 C_BUF_TYPE IBUFDSGTE
must {make_bd_intf_pins_external [get_bd_intf_pins refclk_buf/CLK_IN_D]}
must {set_property name pcie_refclk [get_bd_intf_ports CLK_IN_D_0]}
must {set_property CONFIG.FREQ_HZ 100000000 [get_bd_intf_ports /pcie_refclk]}
want_prop [get_bd_intf_ports /pcie_refclk] CONFIG.FREQ_HZ 100000000 pcie_refclk

ip xdma_0 xdma:4.1 mode_selection Advanced
must {set_property -dict {CONFIG.pl_link_cap_max_link_width X8 CONFIG.pl_link_cap_max_link_speed 8.0_GT/s} [get_bd_cells xdma_0]}
cfg xdma_0 axi_data_width 256_bit axisten_freq 250 en_gt_selection true select_quad GTY_Quad_227 \
    axilite_master_en true xdma_pcie_64bit_en true
foreach {param want} {mode_selection Advanced pl_link_cap_max_link_width X8 pl_link_cap_max_link_speed 8.0_GT/s
                      xdma_axi_intf_mm AXI_Memory_Mapped xdma_rnum_chnl 1 xdma_wnum_chnl 1
                      axilite_master_size 1 axilite_master_scale Megabytes} {
    want_prop [get_bd_cells xdma_0] CONFIG.$param $want xdma_0
}
foreach p {xdma_0/M_AXI xdma_0/M_AXI_LITE} {
    if {[llength [get_bd_intf_pins -quiet $p]] != 1} { puts "FATAL: $p pin missing"; exit 1 }
}
must {make_bd_intf_pins_external [get_bd_intf_pins xdma_0/pcie_mgt]}
must {set_property name pcie_mgt [get_bd_intf_ports pcie_mgt_0]}
must {make_bd_pins_external [get_bd_pins xdma_0/sys_rst_n]}
must {set_property name pcie_perstn [get_bd_ports sys_rst_n_0]}
net refclk_buf/IBUF_DS_ODIV2 xdma_0/sys_clk
net refclk_buf/IBUF_OUT xdma_0/sys_clk_gt

# ---------------- 4x DDR4 ----------------
# PERST# (active low) inverted to drive DDR4 sys_rst (active high)
ip perst_inv util_vector_logic:2.0 C_SIZE 1 C_OPERATION not
must {connect_bd_net [get_bd_ports pcie_perstn] [get_bd_pins perst_inv/Op1]}
set csv_file [lindex [get_files */BLS4G4D240FSB.csv] 0]
for {set i 0} {$i < 4} {incr i} {
    ip ddr4_$i ddr4:2.2
    must {set_property -dict [list \
        CONFIG.C0.DDR4_TimePeriod {833} \
        CONFIG.C0.DDR4_InputClockPeriod {3332} \
        CONFIG.C0.DDR4_CLKOUT0_DIVIDE {5} \
        CONFIG.C0.DDR4_CustomParts $csv_file \
        CONFIG.C0.DDR4_isCustom {true} \
        CONFIG.C0.DDR4_MemoryType {UDIMMs} \
        CONFIG.C0.DDR4_MemoryPart {BLS4G4D240FSB-2400} \
        CONFIG.C0.DDR4_DataWidth {64} \
        CONFIG.C0.DDR4_AxiSelection {true} \
        CONFIG.C0.DDR4_DataMask {DM_DBI_RD} \
    ] [get_bd_cells ddr4_$i]}
    must {set_property -dict {CONFIG.C0.DDR4_AxiIDWidth 7 CONFIG.C0.DDR4_AxiNarrowBurst false
                              CONFIG.C0.DDR4_AxiArbitrationScheme RD_PRI_REG} [get_bd_cells ddr4_$i]}
    foreach {param want} [list TimePeriod 833 InputClockPeriod 3332 CLKOUT0_DIVIDE 5 isCustom true \
            MemoryType UDIMMs MemoryPart BLS4G4D240FSB-2400 DataWidth 64 AxiSelection true DataMask DM_DBI_RD \
            AxiIDWidth 7 AxiNarrowBurst false AxiArbitrationScheme RD_PRI_REG AxiDataWidth 512 Ordering Normal] {
        want_prop [get_bd_cells ddr4_$i] CONFIG.C0.DDR4_$param $want ddr4_$i
    }
    # stored as a path relative to the BD
    set got [get_property CONFIG.C0.DDR4_CustomParts [get_bd_cells ddr4_$i]]
    if {[file tail $got] ne "BLS4G4D240FSB.csv"} { puts "FATAL: ddr4_$i CustomParts = '$got'"; exit 1 }
    puts "MIG_CFG: ddr4_$i DataMask DM_DBI_RD AxiIDWidth 7 AxiNarrowBurst false RD_PRI_REG 833 ps (read back)"
    must {make_bd_intf_pins_external [get_bd_intf_pins ddr4_$i/C0_DDR4]}
    must {make_bd_intf_pins_external [get_bd_intf_pins ddr4_$i/C0_SYS_CLK]}
    net perst_inv/Res ddr4_$i/sys_rst

    # per-channel UI-clock reset
    ip ddr4_c${i}_reset proc_sys_reset:5.0 C_AUX_RESET_HIGH 0
    net ddr4_$i/c0_ddr4_ui_clk ddr4_c${i}_reset/slowest_sync_clk
    net ddr4_$i/c0_ddr4_ui_clk_sync_rst ddr4_c${i}_reset/ext_reset_in
    net ddr4_c${i}_reset/peripheral_aresetn ddr4_$i/c0_ddr4_aresetn
}

# external port names expected by the XDCs.
# NB: renaming a BD port to its CURRENT name is NOT a no-op: Vivado uniquifies against the existing name and silently
# renames it (e.g. C0_DDR4_0 -> C0_DDR4_4), which orphans every XDC constraint. C0_DDR4_0 already has the right name.
foreach {from to} {C0_DDR4_1 C1_DDR4_0 C0_DDR4_2 C2_DDR4_0 C0_DDR4_3 C3_DDR4_0 C0_SYS_CLK_0 dimm0_refclk
                   C0_SYS_CLK_1 dimm1_refclk C0_SYS_CLK_2 dimm2_refclk C0_SYS_CLK_3 dimm3_refclk} {
    must {set_property name $to [get_bd_intf_ports $from]}
}
foreach want {C0_DDR4_0 C1_DDR4_0 C2_DDR4_0 C3_DDR4_0 dimm0_refclk dimm1_refclk dimm2_refclk dimm3_refclk pcie_refclk pcie_mgt} {
    if {[llength [get_bd_intf_ports -quiet $want]] != 1} { puts "FATAL: expected intf port '$want' missing"; exit 1 }
}
if {[llength [get_bd_ports -quiet pcie_perstn]] != 1} { puts "FATAL: expected port 'pcie_perstn' missing"; exit 1 }
foreach n {dimm0_refclk dimm1_refclk dimm2_refclk dimm3_refclk} {
    must {set_property CONFIG.FREQ_HZ 300000000 [get_bd_intf_ports /$n]}
    want_prop [get_bd_intf_ports /$n] CONFIG.FREQ_HZ 300000000 $n
}

# ---------------- engine and ring buffer, both on axi_aclk ----------------
must {create_bd_cell -type module -reference km_top_ipi kmer_0}
must {set_property CONFIG.VERSION 0x$BuildVer [get_bd_cells kmer_0]}
set got [get_property CONFIG.VERSION [get_bd_cells kmer_0]]
if {[catch {expr {$got == "0x$BuildVer"}} eq] || !$eq} { puts "FATAL: kmer_0 CONFIG.VERSION = '$got', wanted 0x$BuildVer"; exit 1 }
must {create_bd_cell -type module -reference km_buf_ipi kbuf_0}
net kmer_0/eng_aborting kbuf_0/eng_aborting
for {set i 0} {$i < 4} {incr i} {
    must {set_property CONFIG.NUM_READ_THREADS $KmReadThreads [get_bd_intf_pins kmer_0/m$i]}
}
ip calib_concat xlconcat:2.1 NUM_PORTS 4
for {set i 0} {$i < 4} {incr i} { net ddr4_$i/c0_init_calib_complete calib_concat/In$i }
net calib_concat/dout kmer_0/calib_in

# ---------------- register slices ----------------
# The value of the "Multi_SLR_Crossing" mode, from the IP's own parameter list (it is not the same list in both IPs)
proc multi_slr {ipdir param cell} {
    set xml [km_read $::env(XILINX_VIVADO)/data/ip/xilinx/$ipdir/component.xml]
    set v [lsort -unique [lmap {all x} [regexp -all -inline {spirit:text="Multi_SLR_Crossing">(\d+)<} $xml] {set x}]]
    if {[llength $v] != 1} { puts "FATAL: $ipdir: Multi_SLR_Crossing values {$v}"; exit 1 }
    puts "RS_MODE: $ipdir Multi_SLR_Crossing = $v; $cell properties {[list_property [get_bd_cells $cell] $param]}"
    return $v
}
for {set i 0} {$i < 4} {incr i} {
    ip rs_ch$i axi_register_slice:2.1
    if {$i == 0} { set m [multi_slr axi_register_slice_v2_1 CONFIG.*REG_* rs_ch0] }
    cfg rs_ch$i REG_AR $m REG_R $m
    cfg rs_ch$i NUM_SLR_CROSSINGS [lindex [km_slr_fact $Slr crossings] $i]
}
foreach c {rs_in rs_out} {
    ip $c axis_register_slice:1.1
    if {$c eq "rs_in"} { set m [multi_slr axis_register_slice_v1_1 CONFIG.*REG_* rs_in] }
    cfg $c REG_CONFIG $m
    cfg $c NUM_SLR_CROSSINGS 1
}

# ---------------- SmartConnects ----------------
ip host_smc smartconnect:1.0 NUM_SI 1 NUM_MI 5 NUM_CLKS 1
bus xdma_0/M_AXI host_smc/S00_AXI
bus host_smc/M04_AXI kbuf_0/s_axi
ip axil_smc smartconnect:1.0 NUM_SI 1 NUM_MI 2 NUM_CLKS 1
bus xdma_0/M_AXI_LITE axil_smc/S00_AXI
bus axil_smc/M00_AXI kmer_0/s_axil
bus axil_smc/M01_AXI kbuf_0/s_axil
for {set i 0} {$i < 4} {incr i} {
    # each path into a channel crosses axi_aclk -> ui_clk once, here
    ip smc_ch$i smartconnect:1.0 NUM_SI 2 NUM_MI 1 NUM_CLKS 2
    net xdma_0/axi_aclk smc_ch$i/aclk
    net ddr4_$i/c0_ddr4_ui_clk smc_ch$i/aclk1
    bus host_smc/M0${i}_AXI smc_ch$i/S00_AXI
    bus kmer_0/m$i rs_ch$i/S_AXI
    bus rs_ch$i/M_AXI smc_ch$i/S01_AXI
    bus smc_ch$i/M00_AXI ddr4_$i/C0_DDR4_S_AXI
}
bus kbuf_0/o rs_in/S_AXIS
bus rs_in/M_AXIS kmer_0/s_axis
bus kmer_0/m_axis rs_out/S_AXIS
bus rs_out/M_AXIS kbuf_0/i
foreach c {kmer_0 kbuf_0 host_smc axil_smc rs_ch0 rs_ch1 rs_ch2 rs_ch3 rs_in rs_out} { net xdma_0/axi_aclk $c/aclk }
# the converting SmartConnects take axi_aresetn, as build002's converting axi_smc does
foreach c {kmer_0 kbuf_0 host_smc axil_smc rs_ch0 rs_ch1 rs_ch2 rs_ch3 rs_in rs_out smc_ch0 smc_ch1 smc_ch2 smc_ch3} {
    net xdma_0/axi_aresetn $c/aresetn
}

# ---------------- address map ----------------
# BD 41-1354 (critical severity by default): validation reports that the five views of a channel at 0 [4G] (kmer_0/m0..m3 and
# xdma_0/M_AXI's ddr4_0) overlap "in the same network". That is the design (BASE_c = 0), decoded per SmartConnect SI. What makes the demotion
# safe is the assertions below: every segment of every master is checked, and the demoted messages are counted.
set_msg_config -id {[BD 41-1354]} -string {{0x0_0000_0000 [ 4G ]} {/SEG_ddr4_}} -new_severity {WARNING}
# {address space, slave segment, offset, range}: the whole map
set G4 0x100000000
set Map {}
for {set i 0} {$i < 4} {incr i} {
    set seg ddr4_$i/C0_DDR4_MEMORY_MAP/C0_DDR4_ADDRESS_BLOCK
    lappend Map xdma_0/M_AXI $seg [expr {$i * $G4}] $G4   kmer_0/m$i $seg 0 $G4
}
lappend Map xdma_0/M_AXI kbuf_0/s_axi/reg0 0x400000000 0x400000 \
            xdma_0/M_AXI_LITE kmer_0/s_axil/reg0 0x00000 0x10000   xdma_0/M_AXI_LITE kbuf_0/s_axil/reg0 0x10000 0x1000
foreach {sp seg off rng} $Map {
    if {[llength [get_bd_addr_segs -quiet $seg]] != 1} { puts "FATAL: slave segment $seg not found"; exit 1 }
    must {assign_bd_address -offset $off -range $rng -target_address_space [get_bd_addr_spaces $sp] [get_bd_addr_segs $seg]}
}
# read it back: each segment where it should be, and no segment beyond the map (assigned or excluded)
puts "ADDRESS MAP:"
foreach {sp seg off rng} $Map {
    dict incr nseg $sp
    set m [get_bd_addr_segs -quiet -of_objects [get_bd_addr_spaces $sp] -filter "NAME =~ *SEG_[lindex [split $seg /] 0]_*"]
    if {[llength $m] != 1} { puts "FATAL: $sp: segments of $seg: {$m} (want 1)"; exit 1 }
    set go [get_property OFFSET $m]; set gr [get_property RANGE $m]
    if {$go != $off || $gr != $rng} { puts "FATAL: $m offset=$go range=$gr, wanted offset=$off range=$rng"; exit 1 }
    puts [format "  %-18s %-60s off=0x%09X range=0x%X" $sp $m $go $gr]
}
dict for {sp n} $nseg {
    set have [llength [get_bd_addr_segs -of_objects [get_bd_addr_spaces $sp]]]
    if {$have != $n} { puts "FATAL: $sp sees $have segments, want $n"; exit 1 }
}
puts "ADDRESS_MAP_OK: [expr {[llength $Map] / 4}] segments in [dict size $nseg] address spaces"

must {validate_bd_design}

# ---------------- assertions on the validated design ----------------
# exactly 4 BD 41-1354 messages: five segments at 0 [4G], reported pairwise in name order (m0-m1, m1-m2, m2-m3, m3-xdma_0)
if {[catch {get_msg_config -id {[BD 41-1354]} -count} n41]} { set n41 "n/a ($n41)" }
puts "BD41_1354_DEMOTED_COUNT: $n41"
if {$n41 ne "4"} { puts "FATAL: $n41 BD 41-1354 messages (want 4: kmer_0/m0..m3 and xdma_0's ddr4_0 at 0)"; exit 1 }

# Clocks. Each smc_ch<c> has S00 and S01 on axi_aclk and M00 on ddr4_<c>'s ui_clk; no other cell takes two clocks, except
# xdma_0, whose sys_clk / sys_clk_gt are the two outputs of the refclk buffer.
proc dom {pin} { get_property CONFIG.CLK_DOMAIN [get_bd_intf_pins $pin] }
set adom [get_property CONFIG.CLK_DOMAIN [get_bd_pins xdma_0/axi_aclk]]
set afrq [get_property CONFIG.FREQ_HZ [get_bd_pins xdma_0/axi_aclk]]
if {$adom eq "" || $afrq ne "250000000"} { puts "FATAL: axi_aclk domain '$adom' freq '$afrq'"; exit 1 }
for {set i 0} {$i < 4} {incr i} {
    set udom [get_property CONFIG.CLK_DOMAIN [get_bd_pins ddr4_$i/c0_ddr4_ui_clk]]
    set s0 [dom smc_ch$i/S00_AXI]; set s1 [dom smc_ch$i/S01_AXI]; set m0 [dom smc_ch$i/M00_AXI]
    if {$udom eq "" || $udom eq $adom || $s0 ne $adom || $s1 ne $adom || $m0 ne $udom || [dom kmer_0/m$i] ne $adom} {
        puts "FATAL: smc_ch$i clock domains S00 '$s0' S01 '$s1' (want $adom) M00 '$m0' (want $udom), kmer_0/m$i '[dom kmer_0/m$i]'"; exit 1
    }
    puts "CLOCK_OK: smc_ch$i S00 S01 $s0 ($afrq Hz), M00 $m0 ([get_property CONFIG.FREQ_HZ [get_bd_pins ddr4_$i/c0_ddr4_ui_clk]] Hz)"
}
set multi {}
foreach c [get_bd_cells] {
    set srcs {}
    foreach p [get_bd_pins -quiet -of_objects $c -filter {TYPE == clk && DIR == I}] {
        set n [get_bd_nets -quiet -of_objects $p]
        lappend srcs [expr {[llength $n] ? [get_bd_pins -quiet -of_objects $n -filter {DIR == O}] : "unconnected:$p"}]
    }
    set srcs [lsort -unique $srcs]
    if {[string match *unconnected:* $srcs]} { puts "FATAL: $c has an unconnected clock pin {$srcs}"; exit 1 }
    if {[llength $srcs] > 1} { lappend multi [string trimleft $c /] }
}
set multi [lsort $multi]
if {$multi ne "smc_ch0 smc_ch1 smc_ch2 smc_ch3 xdma_0"} { puts "FATAL: cells with more than one clock source: {$multi}"; exit 1 }
puts "CLOCK_OK: cells with more than one clock source: {$multi}"

# nothing re-propagated over the settings
for {set i 0} {$i < 4} {incr i} {
    want_prop [get_bd_cells ddr4_$i] CONFIG.C0.DDR4_AxiIDWidth 7 "ddr4_$i (validated)"
    want_prop [get_bd_cells ddr4_$i] CONFIG.C0.DDR4_DataMask DM_DBI_RD "ddr4_$i (validated)"
    foreach pin [list kmer_0/m$i smc_ch$i/S01_AXI] {
        foreach {k v} [list NUM_READ_THREADS $KmReadThreads READ_WRITE_MODE READ_ONLY DATA_WIDTH 512 ADDR_WIDTH 34 ID_WIDTH 6 \
                            NUM_READ_OUTSTANDING 64 MAX_BURST_LENGTH 1 SUPPORTS_NARROW_BURST 0 HAS_BURST 0] {
            want_prop [get_bd_intf_pins $pin] CONFIG.$k $v "$pin (validated)"
        }
    }
    foreach {k v} [list REG_AR 15 REG_R 15 NUM_SLR_CROSSINGS [lindex [km_slr_fact $Slr crossings] $i]] {
        want_prop [get_bd_cells rs_ch$i] CONFIG.$k $v "rs_ch$i (validated)"
    }
}
foreach pin {kbuf_0/o kbuf_0/i kmer_0/s_axis kmer_0/m_axis rs_in/S_AXIS rs_in/M_AXIS rs_out/S_AXIS rs_out/M_AXIS} {
    foreach {k v} {TDATA_NUM_BYTES 32 HAS_TKEEP 1 HAS_TLAST 1 HAS_TREADY 1} { want_prop [get_bd_intf_pins $pin] CONFIG.$k $v "$pin (validated)" }
}
puts "PORT_META_OK: kmer_0/m0..m3 and smc_ch<c>/S01_AXI NUM_READ_THREADS $KmReadThreads, 64 outstanding, 1 beat, 512 bit, ID 6"

# metadata of every hop, and the resolved SmartConnect and slice configurations, for the record
foreach pat {xdma_0/M_AXI host_smc/S00_AXI host_smc/M0*_AXI kbuf_0/s_axi kmer_0/m? rs_ch*/?_AXI smc_ch*/S0*_AXI smc_ch*/M00_AXI ddr4_*/C0_DDR4_S_AXI} {
    set pins [lsort [get_bd_intf_pins $pat]]
    if {[llength $pins] == 0} { puts "FATAL: no intf pins match $pat"; exit 1 }
    foreach pin $pins {
        set v {}
        foreach p {NUM_READ_OUTSTANDING NUM_WRITE_OUTSTANDING MAX_BURST_LENGTH ID_WIDTH DATA_WIDTH NUM_READ_THREADS READ_WRITE_MODE} {
            lappend v "$p=[get_property -quiet CONFIG.$p $pin]"
        }
        puts "DEPTHS: [format %-24s $pin] [join $v { }]"
    }
}
foreach c {smc_ch0 host_smc rs_ch3 rs_in} {
    foreach p [lsort [list_property [get_bd_cells $c] CONFIG.*]] { puts "CELL_CFG: $c $p = [get_property $p [get_bd_cells $c]]" }
}
must {save_bd_design}

must {make_wrapper -files [get_files bd.bd] -top}
must {add_files -norecurse $OutDir/proj/kmer.gen/sources_1/bd/bd/hdl/bd_wrapper.v}
must {set_property top bd_wrapper [current_fileset]}

# records read by build.tcl and the launch scripts
foreach {f v} [list MIG_VARIANT dqterm KM_SLR $Slr] { set fh [open $OutDir/proj/$f w]; puts $fh $v; close $fh }
if {[km_stub]} { set fh [open $OutDir/proj/KM_STUB w]; puts $fh "port stubs instead of the RTL: not buildable"; close $fh }
puts "CREATE_PROJECT_OK"
