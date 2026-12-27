#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Fetch the BCU-1525 DDR4 board files at build time (never committed: they
# are GPLv2, this repository is Apache-2.0). Source: the community repo
# github.com/d953i/Custom_Part_Data_Files, pinned commit below; the same
# files the lab's board_tools shell was proven with (silicon, 70.70 GB/s).
# One local change, as in board_tools (synth/constraints/PROVENANCE.md):
# tFAW for the -2400 grade 13000 ps -> 21000 ps (these DIMMs use 4 Gb x8
# parts with 1 KB pages; found by DDR4 example-design simulation).
# Every resulting file is checked against the sha256 of board_tools's copy.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="$HERE/board_files"
REPO=https://github.com/d953i/Custom_Part_Data_Files.git
COMMIT=f6d71115a5b02911670f7fde021a7758bf70a7fc
LOCAL="${KM_BOARD_FILES_MIRROR:-}"   # lab mirror, used if present
mkdir -p "$OUT"
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
if [ -d "$LOCAL/.git" ] && git -C "$LOCAL" cat-file -e "$COMMIT^{commit}" 2>/dev/null; then
  git clone -q "$LOCAL" "$TMP/src"
else
  git clone -q "$REPO" "$TMP/src"
fi
git -C "$TMP/src" checkout -q "$COMMIT"
for d in 0 1 2 3; do cp "$TMP/src/Boards/Xilinx_BCU1525/BCU1525_DIMM$d.xdc" "$OUT/"; done
cp "$TMP/src/Memory/Crutial_Ballistix_Sport/BLS4G4D240FSB.csv" "$OUT/"
cp "$TMP/src/LICENSE" "$OUT/LICENSE.GPLv2"
sed -i 's/^\(UDIMMs,BLS4G4D240FSB-2400,.*,5000 ps,\)13000 ps,/\121000 ps,/' "$OUT/BLS4G4D240FSB.csv"
cd "$OUT"
sha256sum -c --quiet <<'SUMS'
287c0fb5447ac45415698c2aff6e7e18d7a3a9002d73feb2625ffb15d2981bc5  BCU1525_DIMM0.xdc
d10f314ca6bf54a0da6de559894b0eb42504c84749b5a19e87e1391578040c82  BCU1525_DIMM1.xdc
ebd3d733f87c61d0653085adeb57d0ced391d98b92a83c3d432776314046204a  BCU1525_DIMM2.xdc
219a59fc737e4c6590cd8d988bba7fae290cfdaba9bfcaef1b1e27b0c530d87a  BCU1525_DIMM3.xdc
1d432accb2f6fa9bb68a5a003af10192b17ef1684fc6814737059cfeff677336  BLS4G4D240FSB.csv
SUMS
echo "board files OK in $OUT (GPLv2, not committed)"
