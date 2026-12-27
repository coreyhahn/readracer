# SPDX-License-Identifier: Apache-2.0
# Provenance: copied 2026-12-21 from cores/hbm_sweep/synth/constraints/hs_dq_term.xdc (the lab's own code): the two
#   commands are identical, the comment is shortened.
# km_dq_term.xdc: the DDR4 input termination policy (owner, 2026-11-14; hbm_sweep evidence/gate3/2026-11-13_remediation/
#   FINDINGS.md section 8). It restores the DDR4 IP's own RTT_60 / EQ_LEVEL3 on every DQ, DQS and DM/DBI pin, which the
#   community DIMM XDCs override with RTT_40 / EQ_LEVEL2. It must be LAST in constrs_1 (create_project.tcl and build.tcl
#   assert it: MIG_DQTERM_ORDER). 4 x (64 dq + 8 dqs_t + 8 dqs_c + 8 dm_n) = 352 ports, read back after synthesis and
#   from the routed design (MIG_DQTERM). kmer has no other DDR4 variant.
set_property ODT RTT_60 [get_ports {C*_DDR4_0_dq[*] C*_DDR4_0_dqs_t[*] C*_DDR4_0_dqs_c[*] C*_DDR4_0_dm_n[*]}]
set_property EQUALIZATION EQ_LEVEL3 [get_ports {C*_DDR4_0_dq[*] C*_DDR4_0_dqs_t[*] C*_DDR4_0_dqs_c[*] C*_DDR4_0_dm_n[*]}]
