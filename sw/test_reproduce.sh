#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Self-test of sw/reproduce.sh: the card stage refuses unless every condition holds, and stops at the first failure. Runs in a temporary
# directory with a stub `cardctl` that only writes down how it was called. No card, no device, no data. Then the stage figures on a copy of the
# READMEs, the images and their scripts: it passes as committed and fails when any one image is stale.
set -uo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
C=$T/core; mkdir -p "$C/sw/host/build" "$C/out" "$C/data/expect" "$T/bin"
cp "$HERE/reproduce.sh" "$HERE/env.sh" "$C/sw/"
git -C "$C" init -q && git -C "$C" -c user.name=t -c user.email=t@example.org commit -q --allow-empty -m t
printf 'all:\n' > "$C/sw/host/Makefile"; printf '#!/bin/sh\n' > "$C/sw/host/build/km_host"; chmod +x "$C/sw/host/build/km_host"
for d in hmp_mock_8M_main_paired zymo_mock_1M_main_paired hmp_mock_1M_main_single zymo_mock_1M_main_single hmp_mock_1M_small_paired; do mkdir "$C/data/expect/$d"; done
V=$(bash -c "source '$C/sw/env.sh'; echo \$UV_PROJECT_ENVIRONMENT"); mkdir -p "$V/bin"; printf '#!/bin/sh\n' > "$V/bin/python"; chmod +x "$V/bin/python"
echo bits > "$C/out/kmer.bit"; : > "$C/out/netlist_gate.ok"
H=$(sha256sum < "$C/out/kmer.bit" | cut -c1-64)
cat > "$T/bin/cardctl" <<'S'
#!/bin/sh
echo "$*" >> "$CALLS"
case "$1" in
    may-use) exit "${MAY_USE:-0}" ;;
    exec) case "$*" in *"${FAIL_ON:-no such session}"*) echo "SESSION x VOID"; exit 1 ;; *) echo "SESSION x PASS rows=1" ;; esac ;;
esac
S
chmod +x "$T/bin/cardctl"
export CALLS=$T/calls PATH=$T/bin:$PATH
n=0; bad=0
check() { n=$((n + 1)); if eval "$2"; then echo "PASS $1"; else echo "FAIL $1"; sed 's/^/   | /' "$T/out"; bad=$((bad + 1)); fi; }
r() { : > "$CALLS"; rm -rf "$T/evd"; "$C/sw/reproduce.sh" --evd "$T/evd" "$@" > "$T/out" 2>&1; rc=$?; ex=$(grep -c '^exec' "$CALLS"); }

r;                                              check "no stage: usage, exit 2" '[ $rc = 2 ] && grep -q "The card stage" "$T/out"'
r nonsense;                                     check "an unknown stage" '[ $rc = 2 ]'
r card --bit "$C/out/kmer.bit" --expect-sha256 "$H";  check "card without --card is refused, no cardctl call" '[ $rc = 2 ] && grep -q "needs --card" "$T/out" && [ ! -s "$CALLS" ] && [ ! -e "$T/evd" ]'
check "neither all nor quick has the card or long" '! grep -E "^ +(all|quick)\) STAGES" "$C/sw/reproduce.sh" | grep -qE "card|long" && [ "$(grep -cE "^ +(all|quick)\) STAGES" "$C/sw/reproduce.sh")" = 2 ]'
mkdir -p "$T/full"; : > "$T/full/x"
"$C/sw/reproduce.sh" --evd "$T/full" card_check > "$T/out" 2>&1; rc=$?; check "a non-empty --evd" '[ $rc = 2 ] && grep -q "not empty" "$T/out"'
go() { r --card card --bit "$C/out/kmer.bit" --expect-sha256 "$H"; }
refused() { check "$1" '[ $rc = 1 ] && grep -q "nothing was programmed" "$T/out" && [ "$ex" = 0 ]'; }
r --card card;                                  refused "no bitstream named"
r --card card --bit "$C/out/none.bit" --expect-sha256 "$H";  refused "a bitstream that is not there"
r --card card --bit "$C/out/kmer.bit" --expect-sha256 "${H/%?????/00000}";  refused "another sha256"
: > "$C/out/VOID_wrong"; go;                    refused "a VOID build"; rm "$C/out/VOID_wrong"
rm "$C/out/netlist_gate.ok"; go;                refused "no netlist gate record"; : > "$C/out/netlist_gate.ok"
mv "$C/data/expect/hmp_mock_8M_main_paired" "$T/e"; go;  refused "no expected values"; mv "$T/e" "$C/data/expect/hmp_mock_8M_main_paired"
MAY_USE=1 go;                                   refused "no checkout"
go;                                             check "all conditions: vectors, then two measure sessions" '[ $rc = 0 ] && [ "$ex" = 3 ] && [ "$(grep -o "km_session.py [a-z]*" "$CALLS" | tr "\n" " ")" = "km_session.py vectors km_session.py measure km_session.py measure " ]'
check "may-use is asked before every session" '[ "$(grep -c "^may-use" "$CALLS")" = 4 ]'
check "no timeout, uv or shell between cardctl and the session" '! grep "^exec" "$CALLS" | grep -qE "timeout|uv run|bash"'
FAIL_ON="km_session.py vectors" go;             check "a failed vector session ends the stage" '[ $rc = 1 ] && [ "$ex" = 1 ]'
r card_check --bit "$C/out/kmer.bit" --expect-sha256 "$H";  check "card_check starts no session" '[ $rc = 0 ] && [ "$ex" = 0 ]'

F=$T/repo/cores/kmer; mkdir -p "$F/sw" "$F/docs/media" "$T/uv"
cp "$HERE"/{reproduce.sh,env.sh,km_report.py} "$F/sw/"; cp "$HERE/../README.md" "$F/"
for d in speed race breakeven architecture sample; do cp -r "$HERE/../docs/media/$d" "$F/docs/media/"; done
ln -s "$HERE/../evidence" "$F/evidence"
git -C "$F" init -q && git -C "$F" -c user.name=t -c user.email=t@example.org commit -q --allow-empty -m t
printf '#!/bin/sh\nwhile [ "$1" != python ]; do shift; done; shift; exec python3 "$@"\n' > "$T/uv/uv"; chmod +x "$T/uv/uv"      # the scripts need no package
figures() { rm -rf "$T/evd"; PATH=$T/uv:$PATH "$F/sw/reproduce.sh" --evd "$T/evd" figures > "$T/out" 2>&1; rc=$?; }
figures;                                        check "figures: the committed images fit the data" '[ $rc = 0 ] && [ "$(grep -c "^CHECK OK" "$T/out")" = 7 ]'
for f in speed/speed.svg speed/speed.png race/race.svg race/race.gif breakeven/breakeven.svg breakeven/breakeven.png architecture/read_path_light.svg \
         architecture/read_path_dark.svg architecture/read_path_narrow_light.svg architecture/read_path_narrow_dark.svg architecture/read_path.png sample/cotija.svg sample/hmp_mock.svg; do
    i=$F/docs/media/$f; cp "$i" "$T/keep"
    case "$f" in *.svg) sed -i '0,/<title[^>]*>/s//&An older /' "$i" ;; *.gif) LC_ALL=C sed -i 's/svg sha256 ..../svg sha256 none/' "$i" ;; speed/*) cp "$F/docs/media/breakeven/breakeven.png" "$i" ;; *) cp "$F/docs/media/speed/speed.png" "$i" ;; esac
    figures;                                    check "figures: a stale $f fails" '[ $rc = 1 ] && [ "$(grep -c "^CHECK MISMATCH" "$T/out")" = 1 ] && grep -q "MISMATCH.*image_${f%/*}.log" "$T/out"'
    cp "$T/keep" "$i"
done
echo "$((n - bad)) of $n"; [ $bad = 0 ] && echo "ALL PASS"; [ $bad = 0 ]
