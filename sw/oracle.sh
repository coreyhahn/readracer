#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The Kraken 2 oracle is installed by the owner; this script only finds, identifies and runs it.
# It never downloads, builds or installs anything (the owner's install commands: README.md, "Reproduce", step 1b).
#   oracle.sh check [--files] [--accept-oracle-sha256 H]   one ORACLE line, exit 0 (--files: then the sha256 of every
#                                                          installed file); see the exit codes below
#   oracle.sh run   [--accept-oracle-sha256 H] -- <kraken2 args>        runs the installed kraken2
#   oracle.sh build [--accept-oracle-sha256 H] -- <kraken2-build args>  runs the installed kraken2-build
# Identity (ruling K-21): Kraken 2 source tag 2.17.2, commit 8c190b1b668825935dbf6dee5f969227dc8269bb (the binary reports
# 2.17.1: the tag's VERSION file says so), built by the owner into ~/opt/kraken2-2.17.2; the classify binary's sha256 is
# pinned below. check, run and build all verify it.
# Lookup order: $KM_KRAKEN2_DIR (an explicit choice), the pinned ~/opt/kraken2-2.17.2, then PATH. A different
# ~/opt/kraken2-* is never taken silently: when the pinned directory is absent and another exists, the script refuses
# (exit 6) unless KM_KRAKEN2_DIR names the one to use.
# A classify whose sha256 is not the pin is refused (exit 6) unless --accept-oracle-sha256 <that sha256> (or the
# environment variable KM_ACCEPT_ORACLE_SHA256=<that sha256>, for callers such as compare_oracle.py and
# cpu_baseline.sh) names exactly that hash; every evidence file then records the new hash in the ORACLE line.
# Exit codes: 0 ok; 2 usage; 3 ORACLE ABSENT; 4 kraken2 found but no classify binary; 6 ORACLE MISMATCH (classify
# sha256 not the pin, not accepted) or ORACLE NOT PINNED (another ~/opt/kraken2-* without the pinned one).
set -uo pipefail
PIN_CLASSIFY_SHA256="ec8fccc987eb803a66822ebb21cf688521ba340938fb518ba46c2160a4aa66ce"   # ruling K-21
PIN_DIR="$HOME/opt/kraken2-2.17.2"
ABSENT='ORACLE ABSENT: the oracle is Kraken 2 tag 2.17.2 built by the owner into ~/opt/kraken2-2.17.2 on labhost (README.md, "Reproduce", step 1b)'

has_kraken2() {  # <dir>: prints the directory holding kraken2 (the dir or its bin/), or nothing
    local c
    for c in "$1" "$1/bin"; do
        [ -x "$c/kraken2" ] && { echo "$c"; return 0; }
    done
    return 1
}

NOT_PINNED=""; DIR=""
find_dir() {  # sets DIR to the directory holding kraken2 and kraken2-build (empty: none), or NOT_PINNED when refused
    local d others=()
    if [ -n "${KM_KRAKEN2_DIR:-}" ]; then
        DIR="$(has_kraken2 "$KM_KRAKEN2_DIR")"
        return
    fi
    DIR="$(has_kraken2 "$PIN_DIR")" && return
    for d in "$HOME"/opt/kraken2-*/; do   # a glob, not word-split ls output
        [ -d "$d" ] && has_kraken2 "${d%/}" > /dev/null && others+=("${d%/}")
    done
    if [ "${#others[@]}" -gt 0 ]; then
        NOT_PINNED="ORACLE NOT PINNED: $PIN_DIR is absent and ~/opt holds ${others[*]}; the oracle is tag 2.17.2 (ruling K-21). To use another build name it with KM_KRAKEN2_DIR=<dir> (and --accept-oracle-sha256 <its classify sha256>)"
        return
    fi
    local p; p="$(command -v kraken2 2>/dev/null || true)"
    [ -n "$p" ] && DIR="$(dirname "$(readlink -f "$p")")"
    return 0
}

find_classify() {  # <dir>: the classify binary the wrapper calls
    local dir="$1" c
    for c in "$dir/classify" "$dir/../libexec/classify" "$dir/../lib/kraken2/classify" \
             /usr/lib/kraken2/classify /usr/libexec/kraken2/classify; do
        [ -x "$c" ] && { readlink -f "$c"; return; }
    done
    command -v classify 2>/dev/null
}

cmd="${1:-}"; [ $# -gt 0 ] && shift
FILES=0; ACCEPT="${KM_ACCEPT_ORACLE_SHA256:-}"
while [ $# -gt 0 ]; do
    case "$1" in
        --) shift; break;;
        --files) FILES=1; shift;;
        --accept-oracle-sha256)
            [ $# -ge 2 ] || { echo "oracle.sh: --accept-oracle-sha256 needs a sha256" >&2; exit 2; }
            ACCEPT="$2"; shift 2;;
        *) break;;
    esac
done
case "$cmd" in check|run|build) ;; *) echo "usage: oracle.sh check [--files] [--accept-oracle-sha256 H] | run [--accept-oracle-sha256 H] -- ARGS | build [--accept-oracle-sha256 H] -- ARGS" >&2; exit 2;; esac

find_dir
# messages go to stdout for check (callers record the line), to stderr for run and build
say() { if [ "$cmd" = check ]; then echo "$1"; else echo "$1" >&2; fi; }
if [ -n "$NOT_PINNED" ]; then say "$NOT_PINNED"; exit 6; fi
if [ -z "$DIR" ]; then say "$ABSENT"; exit 3; fi
cls="$(find_classify "$DIR")"
[ -n "$cls" ] || { echo "ORACLE kraken2 found in $DIR but no classify binary" >&2; exit 4; }
sha="$(sha256sum "$cls" | cut -d' ' -f1)"
if [ "$sha" != "$PIN_CLASSIFY_SHA256" ]; then
    if [ -n "$ACCEPT" ] && [ "$ACCEPT" = "$sha" ]; then
        echo "WARNING: $cls sha256=$sha is not the pinned oracle ($PIN_CLASSIFY_SHA256, ruling K-21); accepted by --accept-oracle-sha256" >&2
    else
        say "ORACLE MISMATCH: $cls sha256=$sha is not the pinned oracle's classify sha256=$PIN_CLASSIFY_SHA256 (Kraken 2 tag 2.17.2, ruling K-21); refused. To use it anyway pass --accept-oracle-sha256 $sha (or KM_ACCEPT_ORACLE_SHA256=$sha); every figure then names the new oracle"
        exit 6
    fi
fi
case "$cmd" in
check)
    ver="$("$DIR/kraken2" --version 2>&1 | head -1)"
    echo "ORACLE kraken2 $ver $cls sha256=$sha"
    if [ "$FILES" = 1 ]; then   # sha256 of every installed file (the install directory, then classify if it lies elsewhere)
        for f in "$DIR"/*; do
            [ -f "$f" ] && echo "$(sha256sum "$(readlink -f "$f")" | cut -d' ' -f1)  $f"
        done
        case "$cls" in "$DIR"/*) ;; *) echo "$sha  $cls";; esac
    fi
    ;;
run)   exec "$DIR/kraken2" "$@" ;;
build) exec "$DIR/kraken2-build" "$@" ;;
esac
