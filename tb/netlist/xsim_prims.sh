#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# xsim_prims.sh <work dir (new)>: prims_vl.v against AMD's unisims, primitive by primitive. Last line "PRIMS OK ..." and exit 0, or it failed.
main() {                                    # read as a whole before it runs: the file may be edited meanwhile
set -e
source /opt/Xilinx/Vivado/2024.2/settings64.sh
set -u
H=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd); mkdir "$1"; cd "$1"
sed -E 's/^module (GND|VCC|LUT[1-6]|MUXF[78]|CARRY8|FDRE|FDSE|SRL16E|RAM32X1D|RAM32M16|RAM32M|RAM64M8|RAM64M|DSP48E2|RAMB36E2|RAMB18E2|URAM288)\b/module \1_vl/' "$H/prims_vl.v" > prims.sv
xvlog -sv prims.sv "$H/tb_prims.sv" > xvlog.log; xvlog "$XILINX_VIVADO/data/verilog/src/glbl.v" >> xvlog.log
xelab -mt 3 -L unisims_ver tb_prims glbl -s sim > xelab.log; xsim sim -R > run.log
grep -m30 DIFFERS run.log || true; grep PRIMS run.log; grep -q "PRIMS OK" run.log
}
main "$@"; exit
