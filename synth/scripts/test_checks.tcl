# SPDX-License-Identifier: Apache-2.0
# test_checks.tcl: the report parsers of postimpl_checks.tcl and the roll freshness check of build.tcl, on planted reports and, when given, on a
# build's own reports (read only). Plain tclsh, no Vivado:
#   tclsh synth/scripts/test_checks.tcl [<timing_summary.rpt> [<bus_skew.rpt>]]      last line "TEST_CHECKS n/n OK"
set ::KM_CHECKS_LIB 1
source [file join [file dirname [file normalize [info script]]] postimpl_checks.tcl]
set n 0; set ok 0
# t <name> <expected number of failures, or ">0"> <text one failure must hold> <script that ends in failures in ::km_chk_fails>
proc t {name want text script} {
    incr ::n
    set ::km_chk_fails {}
    if {[catch {uplevel #0 $script} err]} { puts "MISS $name: raised: $err"; return }
    set f $::km_chk_fails; set k [llength $f]
    if {($want eq ">0" ? $k > 0 : $k == $want) && ($text eq "" || [string first $text $f] >= 0)} { incr ::ok; puts "ok   $name: $k failure(s) [string range [lindex $f 0] 0 120]"
    } else { puts "MISS $name: $k failure(s) {[string range $f 0 300]}, wanted $want with '$text'" }
}

# check_timing part of a timing summary, as Vivado 2024.2 writes it (contents and body)
proc ct {args} {
    set names {no_clock constant_clock pulse_width_clock unconstrained_internal_endpoints no_input_delay no_output_delay multiple_clock \
               generated_clocks loops partial_input_delay partial_output_delay latch_loops}
    set v [dict create no_input_delay 1 no_output_delay 4 {*}$args]
    set toc ""; set body ""; set i 0
    foreach k $names {
        incr i
        if {[dict exists $v $k] && [dict get $v $k] eq "absent"} { continue }
        set c [expr {[dict exists $v $k] ? [dict get $v $k] : 0}]
        append toc "$i. checking $k ($c)\n"; append body "$i. checking $k ($c)\n------------------------\n There are $c things.\n\n"
    }
    return "check_timing report\n\nTable of Contents\n-----------------\n$toc\n$body"
}
t ct_clean      0  ""                                     {km_chk_check_timing [ct]}
foreach k {unconstrained_internal_endpoints loops latch_loops multiple_clock} {
    t ct_$k     1  "$k: 3 (want 0)"                       "km_chk_check_timing \[ct $k 3\]"
    t ct_no_$k  1  "$k: unparsed"                         "km_chk_check_timing \[ct $k absent\]"
}
t ct_empty      4  "unparsed"                             {km_chk_check_timing ""}

# report_bus_skew as Vivado 2024.2 writes it. args: slacks
proc bs {args} {
    set s "Bus Skew Report\n\nTable of Contents\n-----------------\n1. Bus Skew Report Summary\n2. Bus Skew Report Per Constraint\n\n1. Bus Skew Report Summary\n--------------------------\n\n"
    append s "Id  Position  From                            To                              Corner  Requirement(ns)  Actual(ns)  Slack(ns)\n"
    append s "--  --------  ------------------------------  ------------------------------  ------  ---------------  ----------  ---------\n"
    set d "\n2. Bus Skew Report Per Constraint\n---------------------------------\n\n"
    set i 0
    foreach x $args {
        incr i
        append s "$i   [expr {260 + $i}]       \[get_cells {a/b_reg\[*\]}\]\n                                              \[get_cells {c/d_reg\[*\]}\]\n"
        append s "                                                                              Slow              4.000       [format %.3f [expr {4 - $x}]]     [format %.3f $x]\n"
        append d "Id: $i\nset_bus_skew -from x -to y 4.000\nRequirement: 4.000ns\nEndpoints: 8\n\nSlack ([expr {$x < 0 ? "VIOLATED" : "MET"}]) :   [format %.3f $x]ns  (requirement - actual skew)\n\n"
    }
    return $s$d
}
t skew_clean    0  ""                                     {km_chk_bus_skew_text [bs 3.2 0.0 1.5]}
t skew_violated >0 "slack -0.100"                         {km_chk_bus_skew_text [bs 3.2 -0.1 1.5]}
t skew_none     >0 "no bus skew constraint"               {km_chk_bus_skew_text [bs]}
t skew_empty    >0 "no bus skew constraint"               {km_chk_bus_skew_text ""}
t skew_cut      >0 "not every constraint"                 {km_chk_bus_skew_text [string map {"     1.500\n" "\n"} [bs 3.2 1.5]]}
t skew_no_body  >0 "not every constraint"                 {km_chk_bus_skew_text [string map {"Id: 2\n" ""} [bs 3.2 1.5]]}
t skew_word     >0 "not every constraint"                 {km_chk_bus_skew_text [string map {"(MET)" "(VIOLATED)"} [bs 1.5]]}

# build.tcl, roll mode: the synthesis must be up to date
proc fresh {v} { if {[catch {km_roll_fresh $v} err]} { lappend ::km_chk_fails $err } }
t roll_fresh    0  ""                                     {fresh 0}
t roll_stale    1  "NEEDS_REFRESH=1"                      {fresh 1}
t roll_unknown  1  "NEEDS_REFRESH="                       {fresh ""}
t roll_called   0  ""                                     {if {![regexp {must \{km_roll_fresh \[get_property NEEDS_REFRESH \[get_runs synth_1\]\]\}} [km_read [file join [file dirname [file normalize [info script]]] build.tcl]]]} { lappend ::km_chk_fails "build.tcl does not call it" }}

# a build's own reports
if {[llength $argv] >= 1} { t real_timing 0 "" {km_chk_check_timing [km_read [lindex $argv 0]]} }
if {[llength $argv] >= 2} {
    t real_skew 0 "" {km_chk_bus_skew_text [km_read [lindex $argv 1]]}
    t real_skew_planted >0 "slack -" {set x [km_read [lindex $argv 1]]; regsub -line {^(.*(?:Slow|Fast)\s+\S+\s+\S+\s+)(\d\S*)$} $x {\1-\2} x; km_chk_bus_skew_text $x}
}
puts "TEST_CHECKS $ok/$n [expr {$ok == $n ? "OK" : "FAILED"}]"
exit [expr {$ok != $n}]
