#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Self-test of sw/oracle.sh's identity rules (ruling K-21, final fix wave): stub kraken2 / classify scripts in a fake
# HOME under mktemp (removed afterwards), a PATH holding only the tools oracle.sh needs, and, when the owner's install
# exists, the real pinned oracle. Covers: absent (exit 3, the new message), the pinned directory preferred over a newer
# ~/opt/kraken2-*, another build without the pinned one refused (exit 6, NOT PINNED) unless KM_KRAKEN2_DIR names it,
# a classify sha256 that is not the pin refused (exit 6, MISMATCH) by check, run and build (the stub is not executed),
# --accept-oracle-sha256 / KM_ACCEPT_ORACLE_SHA256 accepting exactly the named hash, no classify (exit 4), and the real
# install giving the unchanged ORACLE line and --files listing every installed file.
# Usage: sw/test_oracle.sh        (prints PASS / FAIL lines, then ALL PASS or FAILED; exit 0 / 1)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; S="${ORACLE_SH_UNDER_TEST:-$HERE/oracle.sh}"   # the override is for showing the test fail on an older oracle.sh
PIN="ec8fccc987eb803a66822ebb21cf688521ba340938fb518ba46c2160a4aa66ce"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
FAIL=0; ok() { echo "PASS  $1"; }; bad() { echo "FAIL  $1"; FAIL=1; }
expect() { [ "$2" = "$3" ] && ok "$1 ($3)" || bad "$1: got '$2', expected '$3'"; }
has() { case "$2" in *"$3"*) ok "$1";; *) bad "$1: '$3' not in: $2";; esac; }

# the tools oracle.sh calls (the same list as ref/tests/test_classify.py's absent-oracle test), nothing else
mkdir -p "$T/tools"
for t in bash ls sort dirname readlink head sha256sum cut date; do w="$(command -v "$t")" && ln -s "$w" "$T/tools/$t"; done
P="$T/tools"
stub() {  # stub <dir> <tag>: a kraken2 that records each call, a kraken2-build likewise, a classify whose bytes name <tag>
    mkdir -p "$1"
    printf '#!/bin/bash\n[ "$1" = --version ] && { echo "Kraken version STUB-%s"; exit 0; }\necho "kraken2 %s ran" >> "%s/ran.txt"\n' "$2" "$2" "$T" > "$1/kraken2"
    printf '#!/bin/bash\necho "kraken2-build %s ran" >> "%s/ran.txt"\n' "$2" "$T" > "$1/kraken2-build"
    printf '#!/bin/bash\n# classify stub %s\n' "$2" > "$1/classify"
    chmod +x "$1/kraken2" "$1/kraken2-build" "$1/classify"
}
sha() { sha256sum "$1" | cut -d' ' -f1; }
run() {  # run <home> [env...] -- <oracle.sh args>: prints "<rc>|<stdout>|<stderr>"
    local home="$1"; shift; local envs=()
    while [ "$1" != -- ]; do envs+=("$1"); shift; done; shift
    env -i HOME="$home" PATH="$P" "${envs[@]}" "$P/bash" "$S" "$@" > "$T/o" 2> "$T/e"; local rc=$?
    echo "$rc|$(cat "$T/o")|$(cat "$T/e")"
}
rc() { echo "${1%%|*}"; }

# the pin in the script is the K-21 value
expect "pin in oracle.sh is the K-21 classify sha256" "$(sed -n 's/^PIN_CLASSIFY_SHA256="\([0-9a-f]*\)".*/\1/p' "$S")" "$PIN"

# 1. absent
H1="$T/h_absent"; mkdir -p "$H1"
r="$(run "$H1" -- check)"; expect "absent: exit" "$(rc "$r")" 3
has "absent: names the pinned tag and the owner's install step" "$r" "ORACLE ABSENT: the oracle is Kraken 2 tag 2.17.2 built by the owner into ~/opt/kraken2-2.17.2"
case "$r" in *"apt install"*) bad "absent: still asks for apt install";; *) ok "absent: no apt install request";; esac
r="$(run "$H1" -- run -- --version)"; expect "absent: run exit" "$(rc "$r")" 3

# 2. the pinned directory holds a classify that is not the pin -> MISMATCH, refused by check, run and build
H2="$T/h_pinned"; stub "$H2/opt/kraken2-2.17.2" pinned; S2="$(sha "$H2/opt/kraken2-2.17.2/classify")"
r="$(run "$H2" -- check)"; expect "mismatch: check exit" "$(rc "$r")" 6
has "mismatch: message" "$r" "ORACLE MISMATCH: $H2/opt/kraken2-2.17.2/classify sha256=$S2 is not the pinned oracle's classify sha256=$PIN"
rm -f "$T/ran.txt"
r="$(run "$H2" -- run -- --db x)"; expect "mismatch: run exit" "$(rc "$r")" 6
r="$(run "$H2" -- build -- --db x)"; expect "mismatch: build exit" "$(rc "$r")" 6
[ ! -e "$T/ran.txt" ] && ok "mismatch: neither stub was executed" || bad "mismatch: a stub ran: $(cat "$T/ran.txt")"
# 3. accepted by exactly its hash (flag or environment), refused for another hash
r="$(run "$H2" -- check --accept-oracle-sha256 "$S2")"; expect "accept flag: exit" "$(rc "$r")" 0
has "accept flag: ORACLE line with the stub's hash" "$r" "ORACLE kraken2 Kraken version STUB-pinned $H2/opt/kraken2-2.17.2/classify sha256=$S2"
has "accept flag: warning on stderr" "$r" "WARNING: "
r="$(run "$H2" KM_ACCEPT_ORACLE_SHA256="$S2" -- check)"; expect "accept env: exit" "$(rc "$r")" 0
r="$(run "$H2" -- check --accept-oracle-sha256 "$PIN")"; expect "accept of another hash: exit" "$(rc "$r")" 6
r="$(run "$H2" -- run --accept-oracle-sha256 "$S2" -- --db x)"; expect "accept: run exit" "$(rc "$r")" 0
grep -q "kraken2 pinned ran" "$T/ran.txt" 2>/dev/null && ok "accept: run executed the kraken2 of the pinned directory" || bad "accept: run did not execute kraken2"
r="$(run "$H2" -- build --accept-oracle-sha256 "$S2" -- --db x)"; expect "accept: build exit" "$(rc "$r")" 0
r="$(run "$H2" -- check --files --accept-oracle-sha256 "$S2")"
has "--files: classify listed" "$r" "$S2  $H2/opt/kraken2-2.17.2/classify"
has "--files: kraken2-build listed" "$r" "$(sha "$H2/opt/kraken2-2.17.2/kraken2-build")  $H2/opt/kraken2-2.17.2/kraken2-build"

# 4. the pinned directory is preferred over a newer one
H3="$T/h_both"; stub "$H3/opt/kraken2-2.17.2" p; stub "$H3/opt/kraken2-2.18.0" newer; S3="$(sha "$H3/opt/kraken2-2.17.2/classify")"
r="$(run "$H3" -- check --accept-oracle-sha256 "$S3")"; expect "both: exit" "$(rc "$r")" 0
has "both: the pinned directory is used, not the newer" "$r" "$H3/opt/kraken2-2.17.2/classify sha256=$S3"

# 5. another build without the pinned one: refused, unless KM_KRAKEN2_DIR names it (and then the hash rule applies)
H4="$T/h_other"; stub "$H4/opt/kraken2-2.18.0" other; S4="$(sha "$H4/opt/kraken2-2.18.0/classify")"
r="$(run "$H4" -- check)"; expect "not pinned: check exit" "$(rc "$r")" 6
has "not pinned: message names the directory" "$r" "ORACLE NOT PINNED: $H4/opt/kraken2-2.17.2 is absent and ~/opt holds $H4/opt/kraken2-2.18.0"
r="$(run "$H4" -- check --accept-oracle-sha256 "$S4")"; expect "not pinned: a hash alone does not choose the directory" "$(rc "$r")" 6
r="$(run "$H4" -- run -- --x)"; expect "not pinned: run exit" "$(rc "$r")" 6
r="$(run "$H4" KM_KRAKEN2_DIR="$H4/opt/kraken2-2.18.0" -- check)"; expect "named dir, hash not accepted: exit" "$(rc "$r")" 6
has "named dir, hash not accepted: MISMATCH" "$r" "ORACLE MISMATCH"
r="$(run "$H4" KM_KRAKEN2_DIR="$H4/opt/kraken2-2.18.0" -- check --accept-oracle-sha256 "$S4")"; expect "named dir + accepted: exit" "$(rc "$r")" 0

# 6. kraken2 without classify: exit 4 (only reachable when no system classify exists)
if [ -x /usr/lib/kraken2/classify ] || [ -x /usr/libexec/kraken2/classify ]; then echo "SKIP  no-classify case: a system classify exists"
else
    mkdir -p "$T/nocls"; cp "$H4/opt/kraken2-2.18.0/kraken2" "$T/nocls/"
    r="$(run "$H1" KM_KRAKEN2_DIR="$T/nocls" -- check)"; expect "no classify: exit" "$(rc "$r")" 4
fi

# 7. usage
r="$(run "$H1" -- frobnicate)"; expect "usage: exit" "$(rc "$r")" 2

# 8. the real install (the owner's, on labhost): the line is unchanged, --files lists every installed file
if [ -x "$HOME/opt/kraken2-2.17.2/classify" ]; then
    out="$("$S" check)"; rc8=$?
    expect "real: check exit" "$rc8" 0
    expect "real: the ORACLE line is the one every evidence file and vector header carries" "$out" \
        "ORACLE kraken2 Kraken version 2.17.1 $HOME/opt/kraken2-2.17.2/classify sha256=$PIN"
    n_inst="$(ls -1 "$HOME/opt/kraken2-2.17.2" | wc -l)"
    n_list="$("$S" check --files | tail -n +2 | wc -l)"
    expect "real: --files lists every installed file" "$n_list" "$n_inst"
    files="$("$S" check --files)"   # captured: grep -q on a pipe would SIGPIPE the script under pipefail
    has "real: --files has classify with the pin" "$files" "$PIN  $HOME/opt/kraken2-2.17.2/classify"
else
    echo "SKIP  real install: $HOME/opt/kraken2-2.17.2/classify not present on $(hostname -s)"
fi
[ "$FAIL" -eq 0 ] && echo "ALL PASS" || echo "FAILED"; exit "$FAIL"
