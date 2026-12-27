# SPDX-License-Identifier: Apache-2.0
# Provenance: pattern from cores/lz4/synth/constraints/ok1_floorplan.xdc (the lab's own code): SLR geometry, soft pblock.
# km_floorplan.xdc: IMPLEMENTATION ONLY (create_project.tcl sets USED_IN_SYNTHESIS false). One soft pblock: the whole engine in
#   one outer SLR. SLR0 = clock-region rows Y0-4, SLR1 = Y5-9, SLR2 = Y10-14. As committed: SLR0. With KM_SLR=SLR2
#   create_project.tcl rewrites the range in the project's imported copy to X0Y10:X5Y14 (one substitution, asserted).
# Never in a pblock: xdma_0 / PCIe / GTs, the ddr4_* MIGs, kbuf_0.
create_pblock pb_kmer
add_cells_to_pblock [get_pblocks pb_kmer] [get_cells bd_i/kmer_0]
resize_pblock [get_pblocks pb_kmer] -add {CLOCKREGION_X0Y0:CLOCKREGION_X5Y4}
set_property IS_SOFT TRUE [get_pblocks pb_kmer]
