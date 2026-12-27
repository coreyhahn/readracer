# SPDX-License-Identifier: Apache-2.0
# Provenance: derived 2026-12-21 from cores/hbm_sweep/synth/constraints/hs_shell_cdc.xdc (the lab's own code, itself from
#   common/bcu1525_shell/synth/constraints/opus_cdc.xdc): its one rule, kept verbatim.
# km_shell_cdc.xdc: the only clock-domain exception of the kmer shell. calib_in[3:0] are the four MIGs'
#   init_calib_complete levels (ui_clk domains), taken into axi_aclk by km_csr's 2-FF synchroniser (km_top/u_csr).
#   The other crossings are inside the SmartConnects and carry their own generated constraints: no set_clock_groups here,
#   it would override them.
# The pattern must match exactly 4 pins: build.tcl counts them after synthesis (SHELL_CDC_POST_SYNTH), postimpl_checks.tcl
#   asserts the applied exception on the routed design (SHELL_CDC_APPLIED).
set_false_path -to [get_pins -hierarchical -filter {NAME =~ */u_csr/calib_meta_reg[*]/D}]
