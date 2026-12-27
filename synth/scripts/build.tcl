# SPDX-License-Identifier: Apache-2.0
# Provenance: derived 2026-12-21 from cores/hbm_sweep/synth/scripts/build.tcl (the lab's own code). Kept: the three modes, the
#   run steps, the reports, the roll recipe, the stale-bitstream check. Changed for kmer: project kmer, dqterm only, the
#   constraint set asserted again, km_post_synth_checks on the synthesised design before implementation.
# build.tcl: synthesis, implementation and bitstream of a project made by create_project.tcl.
# Usage: vivado -mode batch -source build.tcl -tclargs <out_dir> [synth_only | roll <place_directive>]
#   Writes <out_dir>/reports/ and <out_dir>/checks.log. SYNTH_OK or BUILD_OK is printed only when every check passed.

proc die {msg} { puts "FATAL: $msg"; exit 1 }
# A gate of gates.sh in the out directory; it writes its own lines to build.log
proc shell_gate {args} {
    set rc [catch {exec bash -c {source "$1/gates.sh" && cd "$2" && shift 2 && "$@"} _ $::ScriptDir $::OutDir {*}$args 2>@1} out]
    foreach ln [split $out "\n"] { puts "GATE| $ln" }
    if {$rc} { die "$args failed" }
}
proc must {script} {
    if {[catch {uplevel 1 $script} err]} { die $err }
    return $err
}
if {[llength $argv] < 1} { die "need <out_dir>" }
set OutDir [file normalize [lindex $argv 0]]
set ScriptDir [file dirname [file normalize [info script]]]
set Directive ""
switch -glob -- [lrange $argv 1 end] {
    ""         { set Mode full }
    synth_only { set Mode synth_only }
    "roll ?*"  { set Mode roll; set Directive [lindex $argv 2]; if {[llength $argv] != 3} { die "usage: <out_dir> roll <directive>" } }
    default    { die "unknown arguments after <out_dir>: [lrange $argv 1 end]" }
}
set T0 [clock seconds]
set SynthJobs [expr {[info exists ::env(KM_SYNTH_JOBS)] && $::env(KM_SYNTH_JOBS) ne "" ? $::env(KM_SYNTH_JOBS) : 4}]
if {![regexp {^[1-4]$} $SynthJobs]} { die "KM_SYNTH_JOBS '$SynthJobs' is not 1 to 4" }
set ::KM_CHECKS_LIB 1
must {source -notrace $ScriptDir/postimpl_checks.tcl}

if {[file exists $OutDir/proj/KM_STUB]} { die "$OutDir/proj was made with KM_STUB=1 (port stubs, no RTL): not buildable" }
foreach f {MIG_VARIANT KM_SLR} { if {![file exists $OutDir/proj/$f]} { die "$OutDir/proj/$f missing" } }
if {[string trim [km_read $OutDir/proj/MIG_VARIANT]] ne "dqterm"} { die "proj/MIG_VARIANT is not dqterm: the only DDR4 variant kmer builds" }
set ::env(KM_SLR) [string trim [km_read $OutDir/proj/KM_SLR]]
puts "KM_SLR: [must {km_slr}]"

set_param general.maxThreads 8
must {open_project $OutDir/proj/kmer.xpr}
file mkdir $OutDir/reports
puts "BUILD_MODE: $Mode $Directive"
must {km_constrs_assert}
must {km_rtl_assert $OutDir/inputs}
# the same comparison the post-route checks make, now and not after the implementation
set ::km_chk_fails {}
if {![must {km_chk_inputs $OutDir/inputs}] || [llength $::km_chk_fails]} { die "the imported constraints are not the launch snapshot: $::km_chk_fails" }

if {$Mode ne "roll"} {
    # 4 jobs, --mem 48G: on 2026-12-21 8 jobs filled a 40 GB cap with 100 processes, and 4 (three MIGs and the XDMA) were
    # OOM-killed at 30 GB. KM_SYNTH_JOBS=2 (25 GB) when the host is short of memory.
    must {launch_runs synth_1 -jobs $SynthJobs}
    must {wait_on_run synth_1}
}
if {[get_property PROGRESS [get_runs synth_1]] ne "100%"} { die "synthesis failed" }
# our RTL: unchanged, read from the snapshot, no CRITICAL WARNING (a multi-driven net ends the build here, not after the bitstream)
shell_gate gates_post_synth [expr {$Mode eq "roll" ? "roll" : "full"}]
# the patterns against the real hierarchy, before hours of implementation
must {open_run synth_1 -name synth_1}
must {km_post_synth_checks $OutDir/inputs/km_shell_cdc.xdc}
must {km_xdc_match}
if {$Mode ne "roll"} { must {km_post_synth_reports $OutDir/reports} }
puts "POST_SYNTH_OK: RTL, constraint and port checks passed on the synthesised design"
must {close_design}
if {$Mode eq "synth_only"} {
    puts "SYNTH_OK: synth_1 100% (synth_only: no implementation, no bitstream)"
    exit 0
}

set r [get_runs impl_1]
if {$Mode eq "roll"} {
    puts "ROLL_SYNTH: synth_1 NEEDS_REFRESH=[get_property NEEDS_REFRESH [get_runs synth_1]]"
    must {km_roll_fresh [get_property NEEDS_REFRESH [get_runs synth_1]]}
    set popt AggressiveExplore
    must {set_property STEPS.PLACE_DESIGN.ARGS.DIRECTIVE               $Directive $r}
    must {set_property STEPS.PHYS_OPT_DESIGN.IS_ENABLED                true       $r}
    must {set_property STEPS.PHYS_OPT_DESIGN.ARGS.DIRECTIVE            $popt      $r}
    must {set_property STEPS.POST_ROUTE_PHYS_OPT_DESIGN.IS_ENABLED     true       $r}
    must {set_property STEPS.POST_ROUTE_PHYS_OPT_DESIGN.ARGS.DIRECTIVE $popt      $r}
    puts "FULL_IMPL_CFG: place=$Directive phys_opt=$popt (post-place AND post-route enabled)"
    must {reset_run impl_1}
}
must {launch_runs impl_1 -to_step write_bitstream -jobs 8}
must {wait_on_run impl_1}
if {[get_property PROGRESS $r] ne "100%"} { die "implementation failed" }
must {open_run impl_1}

postimpl_clock_gate $OutDir/reports
must {report_utilization -hierarchical -file $OutDir/reports/utilization_hier.rpt}
must {report_clock_utilization -file $OutDir/reports/clock_util.rpt}
must {report_drc -file $OutDir/reports/drc.rpt}
set wns [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]]
set whs [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -hold]]
puts "TIMING: WNS=$wns WHS=$whs[expr {$Mode eq "roll" ? " DIRECTIVE=$Directive RECIPE=full" : ""}]"

set nfail [km_postimpl_checks $OutDir/reports $OutDir/checks.log [list [get_property DIRECTORY $r]/runme.log] $OutDir/inputs]

set bit [glob -nocomplain $OutDir/proj/kmer.runs/impl_1/*.bit]
if {[llength $bit] != 1} { die "expected one .bit in impl_1, found {$bit}" }
if {[file mtime $bit] < $T0} { die "$bit is older than this run (stale)" }
puts "BITSTREAM: $bit mtime=[clock format [file mtime $bit] -format %Y-%m-%dT%H:%M:%S%z]"
if {$nfail != 0} { die "$nfail post-route check(s) failed (see $OutDir/checks.log)" }
puts "BUILD_OK"
