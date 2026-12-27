#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Final fix wave (I5 + C2): batch.model_identity() at the proof's commit 6316e1f8 and at HEAD, with the six blob ids.
# Run on labhost from cores/kmer: bash evidence/gate0/model_vs_oracle/model_identity_2026-11-27/compute.sh > .../model_identity.txt
set -euo pipefail
cd "$(dirname "$0")/../../../.."   # cores/kmer
source sw/env.sh
REPO="$(git rev-parse --show-toplevel)"
MODS="reads.py scanner.py cht.py k2db.py classify.py batch.py"   # the order batch.model_identity() hashes them in
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
echo "# batch.model_identity(): sha256 over name + NUL + bytes of the six model modules, in the order above (ref/kmer/batch.py)"
echo "# computed $(date -u +%FT%TZ) on $(hostname -s); HEAD = $(git rev-parse HEAD)"
for rev in 6316e1f8 HEAD; do
  full="$(git rev-parse "$rev")"
  echo
  echo "## $rev ($full)"
  for m in $MODS; do echo "blob $(git rev-parse "$rev:cores/kmer/ref/kmer/$m")  cores/kmer/ref/kmer/$m"; done
  rm -rf "$W/t"; mkdir -p "$W/t"
  git -C "$REPO" archive "$full" cores/kmer/ref/kmer | tar -x -C "$W/t"
  echo "command: git archive $rev cores/kmer/ref/kmer | tar -x -C T; kmpy -c 'import sys; sys.path.insert(0, \"T/cores/kmer/ref\"); from kmer import batch; print(batch.model_identity())'"
  echo "model_identity $(kmpy -c "import sys; sys.path.insert(0, '$W/t/cores/kmer/ref'); from kmer import batch; print(batch.model_identity())")"
done
echo
echo "## working tree"
echo "command: kmpy -c 'import sys; sys.path.insert(0, \"ref\"); from kmer import batch; print(batch.model_identity())'"
echo "model_identity $(kmpy -c "import sys; sys.path.insert(0, 'ref'); from kmer import batch; print(batch.model_identity())")"
echo "git status of the six modules: $(git status --short -- $(for m in $MODS; do echo ref/kmer/$m; done) | wc -l) changed"
