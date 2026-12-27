#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Fetch the pinned Kraken 2 index archives and metagenome read sets used by kmer.
#   fetch_data.sh [index-main|index-small|reads|ncbi|all]      (default: all)
#                                        ncbi: NCBI's taxonomy and the 22 genomes of ref/ncbi22.tsv (102 MB), for the vector set `real`
#   fetch_data.sh sample                 the whole real sample of MEASUREMENT.md, "A whole sample" (16.8 GB compressed, about 70 GB
#                                        uncompressed); never part of `all`
#   fetch_data.sh link SRC_DATA_DIR    instead of downloading, symlink every pinned input (the two index archives, their
#                                      publisher md5 lists and extracted db/ directories, the four .fastq.gz and the cuts)
#                                      from another checkout's data/ on this host into this data/; nothing is downloaded
#                                      or written into SRC. Then `fetch_data.sh all` downloads only `ncbi` and checks every
#                                      pin, size and publisher md5 as for a fresh download (README "Reproduce", step 1).
# Data lands in cores/kmer/data/ (git-ignored; override with KM_DATA). Downloads are
# DATA ONLY: never executed. Each download has its own directory; resumable (curl -C -
# into <file>.part) and idempotent; sha256 written next to each file as <file>.sha256.
# check_pin / ALLOW_SHA_CHANGE rule: copied from cores/regex100g/sw/fetch_data.sh
# (this repository, 2026-11-03), extended to name the pin variable in the error.
# Run on labhost under agentctl (the lab's working rules host rule).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="${KM_DATA:-$HERE/data}"
WHAT="${1:-all}"

NCBI="https://ftp.ncbi.nlm.nih.gov"
TAXDMP=taxdmp_2026-11-01.zip
SIZE_TAXDMP=79960131
PIN_TAXDMP="bca3df962e06e9d27bb94aa93d56ed2f0e2190dc32dbb03f4be6ad13153ecc02"

# --- Pinned values (taken 2026-11-26 from the first download) -------------------
S3="https://genome-idx.s3.amazonaws.com/kraken"
URL_INDEX_MAIN="$S3/k2_standard_16_GB_20261022.tar.gz"
URL_INDEX_MAIN_MD5="$S3/standard_16_GB_20261022/standard_16_GB.md5"
URL_INDEX_SMALL="$S3/k2_viral_20261022.tar.gz"
URL_INDEX_SMALL_MD5="$S3/viral_20261022/viral.md5"
SIZE_INDEX_MAIN=11989783342
SIZE_INDEX_SMALL=589941425
PIN_INDEX_MAIN="c8b478527d6da6e57766c4ebb7d4ababa49f5e4faa6d2c7ee58364e6aa7b1657"
PIN_INDEX_SMALL="1532b484559347bed98c686cb6b0671910f971d358c3873ba184d7ae6778cfa4"
# hmp_mock = ENA SRR2822457 (HMP mock community, Illumina, PAIRED, 15,396,579 pairs)
ENA="https://ftp.sra.ebi.ac.uk/vol1/fastq"
URL_HMP_1="$ENA/SRR282/007/SRR2822457/SRR2822457_1.fastq.gz"
URL_HMP_2="$ENA/SRR282/007/SRR2822457/SRR2822457_2.fastq.gz"
MD5_HMP_1="52699a2299a732240aa9c06158bc4177"   # ENA file report
MD5_HMP_2="c9bf804dae4f067dccdfa628bed00197"
SIZE_HMP_1=1319177425
SIZE_HMP_2=1389618323
PIN_HMP_1="655db6d7412f3e875e6dd010ec06c629f10f9f63386296ba310e37abdfe8ec7c"
PIN_HMP_2="0b0d3721dedd9e32ac0b1f9e72b207bd60c1aa5be5a6f1df751c077553720901"
PIN_HMP_CUT_1="53be1b78b44b7198da8bbc22b119fc16da1636bc9c0ab91373cea2654b23dce9"
PIN_HMP_CUT_2="089c5ea385e3d13ce261c08734f75f5ec95683f5d9156ac6c07b678c0aeea2ed"
# zymo_mock = ENA ERR10162502 (study PRJEB55832, sample_title ZymoMock, PAIRED, 7,592,469 pairs = ENA's 15,184,938 reads counted per mate;
#   976.5 M bases per mate file, 1,953,155,556 over both)
URL_ZYMO_1="$ENA/ERR101/002/ERR10162502/ERR10162502_1.fastq.gz"
URL_ZYMO_2="$ENA/ERR101/002/ERR10162502/ERR10162502_2.fastq.gz"
MD5_ZYMO_1="2866275cf0650df62f3cde5d6a0998e5"  # ENA file report
MD5_ZYMO_2="ddc144c7aeff2c12204dab5b727f2712"
SIZE_ZYMO_1=603779379
SIZE_ZYMO_2=617033598
PIN_ZYMO_1="2d1e0ef1b7afc54e04eae02546405a2f166b17de39aa905dc5dd662a7ff88942"
PIN_ZYMO_2="4d34022fb60c8a6f9f948aa1803ab8769a875593d821a50237521aee59fdfdb9"
PIN_ZYMO_CUT_1="bb087cb4a2ad7982f0254722798ff80ca693f781924c2a5b1ed6d98d995e0de8"
PIN_ZYMO_CUT_2="1a023b5552432a106c1515247b66b4d1788fa6a8ca7e889a29b475113d0aa6c8"
N_READS=1000000
# The pinned 8,000,000-pair cut of hmp_mock (fix wave 1, ruling K-16): the CPU baseline, the model-versus-oracle proof and
# later silicon runs all read these byte-identical files. hmp_mock only; made like the 1,000,000-pair cut, from the .gz on disk.
N_READS_BIG=8000000
PIN_HMP_CUT8M_1="89bb200a918ab0fd3b1743f0e9b4a4fdf0bcf601250ff003b2f4bfa7a2efb11c"
PIN_HMP_CUT8M_2="fceb88873814b9bb5251b7c57705f8c515c5a2505347bb66b119e8d95bd8fae1"

# cotija = ENA SRR2081070 (study PRJNA286900, "Cotija cheese metagenome", Illumina HiSeq 2000, PAIRED 2 x 101, 133,229,485 pairs). The md5
# are the ENA file report's. The sha256 are not known before the first download (FIRST_DOWNLOAD=1 prints them) and are then filled in here;
# they are not named PIN_*, so that an empty one does not stop the other downloads.
N_READS_COTIJA=133229485
URL_COTIJA_1="$ENA/SRR208/000/SRR2081070/SRR2081070_1.fastq.gz"
URL_COTIJA_2="$ENA/SRR208/000/SRR2081070/SRR2081070_2.fastq.gz"
MD5_COTIJA_1="ac15853c6f406c99ba41e730ab17a9e2"
MD5_COTIJA_2="632371e846d51963c766179f3800057c"
SIZE_COTIJA_1=8569751556
SIZE_COTIJA_2=8228338004
SAMPLE_PIN_COTIJA_1="0f1a7616f130fe36e6fa197d6e3d4896cb8a518b0a008cc9b6a15f5d31016d3d"
SAMPLE_PIN_COTIJA_2="6abe73d7668b016005ca1baf20e9772d2764cefaa21ebc6c40a5f9f607aa191b"
SAMPLE_PIN_COTIJA_ALL_1="75af361a4c5e80ea270cbe223ff8697d5cfbea57e2361447147c25a3cfbe3808"
SAMPLE_PIN_COTIJA_ALL_2="047cab5f6da507ac8514d2760f3e392fe256e536db0d75ae6dd1c6c39bb34f09"

# A sha256 mismatch FAILS (exit 1) and names the pin. ALLOW_SHA_CHANGE=1 accepts a new
# file (warns, writes <file>.sha256.changed); every evidence run must then be redone.
# An EMPTY pin also fails (exit 1) unless FIRST_DOWNLOAD=1: then it only prints the sha256 (the very
# first download of a new file, to be written into this script).
ALLOW_SHA_CHANGE="${ALLOW_SHA_CHANGE:-0}"
FIRST_DOWNLOAD="${FIRST_DOWNLOAD:-0}"
if [ "$FIRST_DOWNLOAD" != 1 ]; then
    for v in ${!PIN_@}; do
        [ -n "${!v}" ] || { echo "ERROR: $v is empty. Every pin is filled; set it, or run with FIRST_DOWNLOAD=1 to print the sha256 of a new file." >&2; exit 1; }
    done
fi

check_pin() {  # check_pin <dir> <file> <pin> <pin-name>
    local dir="$1" file="$2" pin="$3" name="${4:-pin}" got
    got="$(cd "$dir" && sha256sum "$file" | cut -d' ' -f1)"
    if [ -z "$pin" ]; then
        [ "$FIRST_DOWNLOAD" = 1 ] || { echo "ERROR: $name is empty (FIRST_DOWNLOAD=1 prints the sha256 of a new file)" >&2; exit 1; }
        echo "UNPINNED: $name = \"$got\"  ($file)" >&2
        (cd "$dir" && echo "$got  $file" | tee "$file.sha256")
        return 0
    fi
    if [ "$got" = "$pin" ]; then
        (cd "$dir" && echo "$got  $file" | tee "$file.sha256")
        rm -f "$dir/$file.sha256.changed"
        return 0
    fi
    if [ "$ALLOW_SHA_CHANGE" = "1" ]; then
        echo "WARNING: $name: $file sha256 $got differs from pin $pin (ALLOW_SHA_CHANGE=1: accepted;" \
             "every downstream number changes, redo all evidence)" >&2
        (cd "$dir" && echo "$got  $file" | tee "$file.sha256")
        echo "pin $pin replaced by $got on $(date -Iseconds) (ALLOW_SHA_CHANGE=1)" > "$dir/$file.sha256.changed"
        return 0
    fi
    echo "ERROR: $name: $dir/$file sha256 $got differs from pin $pin." >&2
    echo "       The upstream file changed; every downstream number would change." >&2
    echo "       Restore the pinned file or rerun with ALLOW_SHA_CHANGE=1." >&2
    exit 1
}

log() { echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] $*"; }
size_of() { stat -L -c %s "$1"; }   # -L: the size of a linked file is its target's (link mode; without it a link reads as ~90 B)

# ENA throttles one connection to ~60-200 KB/s, so a file is fetched as CONNS byte ranges
# in parallel into <file>.part.<i> (each resumable with curl -C -), then joined.
CONNS="${CONNS:-12}"; CONNS_ALL=$CONNS
download_ranged() {  # download_ranged <url> <outfile> <size>
    local url="$1" out="$2" size="$3" i lo hi want have pids=() rc=0 round
    local chunk=$(( (size + CONNS - 1) / CONNS ))
    for round in 1 2 3 4 5; do
        pids=(); rc=0
        for ((i = 0; i < CONNS; i++)); do
            lo=$((i * chunk)); hi=$((lo + chunk - 1)); [ "$hi" -lt "$size" ] || hi=$((size - 1))
            want=$((hi - lo + 1)); have="$(stat -c %s "$out.part.$i" 2>/dev/null || echo 0)"
            [ "$have" -le "$want" ] || { echo "ERROR: $out.part.$i is $have bytes, larger than its range of $want bytes; remove $out.part.$i and rerun" >&2; exit 2; }
            [ "$have" -lt "$want" ] || continue
            ( rc_c=0
              curl -fsS --retry 3 -r "$((lo + have))-$hi" -o "$out.part.$i.new" "$url" || rc_c=$?
              # keep whatever arrived (a failed curl leaves a valid prefix): the next round resumes after it
              cat "$out.part.$i.new" >> "$out.part.$i"; rm -f "$out.part.$i.new"
              exit "$rc_c" ) &
            pids+=($!)
        done
        for p in "${pids[@]}"; do wait "$p" || rc=1; done
        [ "$rc" = 0 ] && break
        log "range retry round $round"; sleep 10
    done
    [ "$rc" = 0 ] || { echo "ERROR: download of $url failed; rerun to resume" >&2; exit 2; }
    for ((i = 0; i < CONNS; i++)); do cat "$out.part.$i"; done > "$out.joined"
    local got; got="$(stat -c %s "$out.joined")"
    if [ "$got" != "$size" ]; then
        rm -f "$out.joined"
        echo "ERROR: the joined $out is $got bytes, expected $size; the part files are kept: remove $out.part.* and rerun" >&2; exit 2
    fi
    rm -f "$out".part.*
    mv "$out.joined" "$out"
}

fetch() {  # fetch <subdir> <url> <file> <size> <pin> <pin-name> [<publisher-md5>]
    local dir="$DATA/$1" url="$2" file="$3" size="$4" pin="$5" name="$6" md5="${7:-}"
    mkdir -p "$dir"
    if [ ! -f "$dir/$file" ]; then
        log "download $url"
        download_ranged "$url" "$dir/$file" "$size"
    fi
    local got; got="$(size_of "$dir/$file")"
    [ "$got" = "$size" ] || { echo "ERROR: $name: $file is $got bytes, expected $size; remove $dir/$file and rerun" >&2; exit 1; }
    log "size ok: $file $got bytes"
    if [ -n "$md5" ]; then
        local m; m="$(md5sum "$dir/$file" | cut -d' ' -f1)"
        [ "$m" = "$md5" ] || { echo "ERROR: $file md5 $m differs from the publisher's $md5; remove $dir/$file and rerun" >&2; exit 1; }
        log "publisher md5 ok: $file $md5"
    fi
    check_pin "$dir" "$file" "$pin" "$name"
}

check_tar_members() {  # check_tar_members <tarball> <members-file>: refuse unsafe members, before anything is extracted
    # Called as `check_tar_members ... || exit 1`, so set -e is off in here: every listing is checked explicitly (parked
    # W1: a failing `tar -t` used to leave an empty list that passed the member checks).
    local tb="$1" members="$2" tv
    tar -tzf "$tb" > "$members" || { echo "ERROR: cannot list $tb (tar -t failed); refusing to extract" >&2; return 1; }
    [ -s "$members" ] || { echo "ERROR: $tb lists no member; refusing to extract" >&2; return 1; }
    if grep -qE '(^/|(^|/)\.\.(/|$))' "$members"; then
        echo "ERROR: $tb has an absolute or .. member; refusing to extract" >&2; return 1
    fi
    # the type column of `tar -tv` (first character of each line): only regular files ("-") and directories ("d") are accepted;
    # symlinks, hardlinks, devices and fifos are refused
    tv="$(tar -tvzf "$tb")" || { echo "ERROR: cannot list $tb (tar -tv failed); refusing to extract" >&2; return 1; }
    local bad; bad="$(printf '%s\n' "$tv" | grep -v '^[-d]' | head -3 || true)"
    if [ -n "$bad" ]; then
        echo "ERROR: $tb has a member that is not a regular file or directory (first ones below); refusing to extract" >&2
        echo "$bad" >&2; return 1
    fi
}

check_archive_md5() {  # check_archive_md5 <dir> <tarball> <md5-list>: the archive against its own line in the publisher's list
    # (parked W6: the lists carry a line for the archive itself, e.g. "98dfe75... k2_standard_16_GB_20261022.tar.gz")
    local dir="$1" tb="$2" ml="$3" line n
    n="$(grep -cE "^[0-9a-f]{32}  $tb\$" "$ml" || true)"
    [ "$n" = 1 ] || { echo "ERROR: $ml has $n lines for $tb (one expected); remove $ml and rerun" >&2; return 1; }
    line="$(grep -E "^[0-9a-f]{32}  $tb\$" "$ml")"
    (cd "$dir" && printf '%s\n' "$line" | md5sum -c -) || { echo "ERROR: $dir/$tb md5 differs from the publisher's list $ml; remove $dir/$tb and rerun" >&2; return 1; }
    log "publisher md5 ok: $tb ${line%% *}"
}

safe_extract() {  # safe_extract <subdir> <tarball> <md5list-url>   (into <subdir>/db)
    local dir="$DATA/$1" tb="$2" md5url="$3"
    local ml="$dir/$(basename "$md5url")"
    if [ ! -s "$ml" ]; then   # download to .part, rename only a list that holds all three .k2d lines
        rm -f "$ml.part"
        curl -fL --retry 3 -o "$ml.part" "$md5url"
        mv "$ml.part" "$ml"
    fi
    local nk; nk="$(grep -cE ' (hash|opts|taxo)\.k2d$' "$ml" || true)"
    [ "$nk" = 3 ] || { echo "ERROR: $ml has $nk of the 3 lines for hash.k2d, opts.k2d and taxo.k2d; remove $ml and rerun" >&2; exit 1; }
    log "publisher md5 list: $(cd "$dir" && sha256sum "$(basename "$ml")")"
    check_archive_md5 "$dir" "$tb" "$ml" || exit 1   # before the archive is listed or extracted
    if [ ! -d "$dir/db" ]; then
        log "list $tb"
        check_tar_members "$dir/$tb" "$dir/$tb.members" || exit 1
        rm -rf "$dir/db.part"; mkdir -p "$dir/db.part"
        log "extract $tb"
        tar -xzf "$dir/$tb" -C "$dir/db.part" --no-same-owner --no-same-permissions
        mv "$dir/db.part" "$dir/db"
    fi
    # the tar may hold files in a subdirectory; verify those named in the publisher's list
    local base; base="$dir/db"
    if [ ! -e "$base/hash.k2d" ]; then base="$(dirname "$(find "$dir/db" -name hash.k2d | head -1)")"; fi
    log "publisher md5 check of extracted files in $base"
    (cd "$base" && grep -E ' (hash|opts|taxo)\.k2d$' "$ml" | md5sum -c -)
    (cd "$base" && sha256sum ./*.k2d | tee "$dir/k2d.sha256")
    ls -l "$base"/*.k2d
}

cut_reads() {  # cut_reads <subdir> <set> <mate> <pin> <pin-name> [<records>]: first N records (default N_READS), uncompressed
    local dir="$DATA/$1" set="$2" m="$3" pin="$4" name="$5" nrec="${6:-$N_READS}"
    local out="${set}_${nrec}_${m}.fastq"
    if [ ! -f "$dir/$out" ]; then
        log "cut first $nrec records of $set mate $m"
        # head closes the pipe early: gzip then dies of SIGPIPE, which is expected here
        ( set +o pipefail; gzip -dc "$dir/$(basename "${URLS[$m]}")" | head -n $((4 * nrec)) > "$dir/$out.part" )
        local n; n="$(wc -l < "$dir/$out.part")"
        [ "$n" = $((4 * nrec)) ] || { echo "ERROR: cut has $n lines, expected $((4 * nrec))" >&2; exit 1; }
        mv "$dir/$out.part" "$dir/$out"
    fi
    check_pin "$dir" "$out" "$pin" "$name"
}

check_mates() {  # check_mates <subdir> <set> <records>: mate 1 and mate 2 of a cut name the same record, record by record
    local dir="$DATA/$1" set="$2" nrec="$3" r
    local f1="$dir/${set}_${nrec}_1.fastq" f2="$dir/${set}_${nrec}_2.fastq"
    # the name is the header's first word without a trailing /1 or /2 (hmp_mock: "@SRR2822457.1 D87...:1808/1", zymo_mock:
    # "@ERR10162502.1 NB55...:16063/1": the first word is the run accession and the read number)
    r="$(paste -d'\t' <(awk 'NR % 4 == 1 {print $1}' "$f1") <(awk 'NR % 4 == 1 {print $1}' "$f2") |
         awk -F'\t' -v n="$nrec" '{a = $1; b = $2; sub(/\/[12]$/, "", a); sub(/\/[12]$/, "", b)
                      if (a != b) {print "record " NR ": mate 1 \"" $1 "\" against mate 2 \"" $2 "\""; bad = 1; exit 1}}
                      END {if (!bad && NR != n) {print "only " NR " paired headers, expected " n; exit 1}}')" || {
        echo "ERROR: $set cut of $nrec records: mate names differ at $r" >&2; exit 1; }
    log "mate names agree record by record: $set $nrec records"
}

do_reads() {  # do_reads <set> <url1> <url2> <md5_1> <md5_2> <size1> <size2> <pin1> <pin2> <cutpin1> <cutpin2> <NAME>
    local set="$1" nm="${12}"
    URLS=([1]="$2" [2]="$3")
    fetch "reads/$set" "$2" "$(basename "$2")" "$6" "$8" "PIN_${nm}_1" "$4"
    fetch "reads/$set" "$3" "$(basename "$3")" "$7" "$9" "PIN_${nm}_2" "$5"
    cut_reads "reads/$set" "$set" 1 "${10}" "PIN_${nm}_CUT_1"
    cut_reads "reads/$set" "$set" 2 "${11}" "PIN_${nm}_CUT_2"
    check_mates "reads/$set" "$set" "$N_READS"
}
declare -A URLS

link_data() {  # link_data SRC_DATA_DIR: symlink every pinned input from another checkout's data/ (no download, SRC untouched)
    local src="$1" rel
    [ -d "$src" ] || { echo "ERROR: $src is not a directory" >&2; exit 2; }
    src="$(cd "$src" && pwd)"
    [ "$src" != "$(mkdir -p "$DATA" && cd "$DATA" && pwd)" ] || { echo "ERROR: $src is this data/ itself" >&2; exit 2; }
    for rel in "index_main/$(basename "$URL_INDEX_MAIN")" "index_main/$(basename "$URL_INDEX_MAIN_MD5")" index_main/db \
               "index_small/$(basename "$URL_INDEX_SMALL")" "index_small/$(basename "$URL_INDEX_SMALL_MD5")" index_small/db \
               "reads/hmp_mock/$(basename "$URL_HMP_1")" "reads/hmp_mock/$(basename "$URL_HMP_2")" \
               "reads/hmp_mock/hmp_mock_${N_READS}_1.fastq" "reads/hmp_mock/hmp_mock_${N_READS}_2.fastq" \
               "reads/hmp_mock/hmp_mock_${N_READS_BIG}_1.fastq" "reads/hmp_mock/hmp_mock_${N_READS_BIG}_2.fastq" \
               "reads/zymo_mock/$(basename "$URL_ZYMO_1")" "reads/zymo_mock/$(basename "$URL_ZYMO_2")" \
               "reads/zymo_mock/zymo_mock_${N_READS}_1.fastq" "reads/zymo_mock/zymo_mock_${N_READS}_2.fastq"; do
        [ -e "$src/$rel" ] || { echo "ERROR: $src/$rel does not exist; nothing more linked" >&2; exit 1; }
        [ ! -e "$DATA/$rel" ] && [ ! -L "$DATA/$rel" ] || { echo "ERROR: $DATA/$rel exists; link_data only fills an empty data/" >&2; exit 2; }
        mkdir -p "$(dirname "$DATA/$rel")"
        ln -s "$src/$rel" "$DATA/$rel"
        log "linked $rel -> $src/$rel"
    done
    log "done: link (now run: fetch_data.sh all, which checks every pin without downloading)"
}

if [ "$WHAT" = --test-only ]; then   # TEST ONLY (sw/test_fetch_data.sh): run one check function on given files
    shift; f="${1:-}"; shift || true
    case "$f" in check_tar_members|check_archive_md5|size_of) "$f" "$@"; exit $?;; *) echo "usage: $0 --test-only check_tar_members|check_archive_md5|size_of ARGS" >&2; exit 2;; esac
fi
if [ "$WHAT" = link ]; then link_data "${2:-}"; exit 0; fi
case "$WHAT" in index-main|index-small|reads|ncbi|all|sample) ;; *) echo "usage: $0 [index-main|index-small|reads|ncbi|all|sample] | link SRC_DATA_DIR" >&2; exit 2;; esac
log "fetch_data.sh $WHAT, DATA=$DATA"; df -h "$DATA" 2>/dev/null | tail -1 || true

if [ "$WHAT" = index-small ] || [ "$WHAT" = all ]; then
    fetch index_small "$URL_INDEX_SMALL" "$(basename "$URL_INDEX_SMALL")" "$SIZE_INDEX_SMALL" "$PIN_INDEX_SMALL" PIN_INDEX_SMALL
    safe_extract index_small "$(basename "$URL_INDEX_SMALL")" "$URL_INDEX_SMALL_MD5"
fi
if [ "$WHAT" = ncbi ] || [ "$WHAT" = all ]; then
    CONNS=1         # small files: one connection
    fetch ncbi "$NCBI/pub/taxonomy/taxdump_archive/$TAXDMP" "$TAXDMP" "$SIZE_TAXDMP" "$PIN_TAXDMP" PIN_TAXDMP
    while IFS=$'\t' read -r acc asm _taxon size sha _organism; do
        case "$acc" in \#*) continue;; esac
        fetch ncbi/genomes "$NCBI/genomes/all/${acc:0:3}/${acc:4:3}/${acc:7:3}/${acc:10:3}/${acc}_$asm/${acc}_${asm}_genomic.fna.gz" "${acc}_${asm}_genomic.fna.gz" "$size" "$sha" "ref/ncbi22.tsv: $acc"
    done < "$HERE/ref/ncbi22.tsv"
    CONNS="${CONNS_ALL}"
fi
if [ "$WHAT" = reads ] || [ "$WHAT" = all ]; then
    do_reads hmp_mock "$URL_HMP_1" "$URL_HMP_2" "$MD5_HMP_1" "$MD5_HMP_2" "$SIZE_HMP_1" "$SIZE_HMP_2" \
             "$PIN_HMP_1" "$PIN_HMP_2" "$PIN_HMP_CUT_1" "$PIN_HMP_CUT_2" HMP
    # the pinned 8 M-pair cut (URLS still names hmp_mock here; zymo_mock has none)
    cut_reads reads/hmp_mock hmp_mock 1 "$PIN_HMP_CUT8M_1" PIN_HMP_CUT8M_1 "$N_READS_BIG"
    cut_reads reads/hmp_mock hmp_mock 2 "$PIN_HMP_CUT8M_2" PIN_HMP_CUT8M_2 "$N_READS_BIG"
    check_mates reads/hmp_mock hmp_mock "$N_READS_BIG"
    do_reads zymo_mock "$URL_ZYMO_1" "$URL_ZYMO_2" "$MD5_ZYMO_1" "$MD5_ZYMO_2" "$SIZE_ZYMO_1" "$SIZE_ZYMO_2" \
             "$PIN_ZYMO_1" "$PIN_ZYMO_2" "$PIN_ZYMO_CUT_1" "$PIN_ZYMO_CUT_2" ZYMO
fi
if [ "$WHAT" = index-main ] || [ "$WHAT" = all ]; then
    fetch index_main "$URL_INDEX_MAIN" "$(basename "$URL_INDEX_MAIN")" "$SIZE_INDEX_MAIN" "$PIN_INDEX_MAIN" PIN_INDEX_MAIN
    safe_extract index_main "$(basename "$URL_INDEX_MAIN")" "$URL_INDEX_MAIN_MD5"
fi
if [ "$WHAT" = sample ]; then
    URLS=([1]="$URL_COTIJA_1" [2]="$URL_COTIJA_2")
    fetch reads/cotija "$URL_COTIJA_1" "$(basename "$URL_COTIJA_1")" "$SIZE_COTIJA_1" "$SAMPLE_PIN_COTIJA_1" SAMPLE_PIN_COTIJA_1 "$MD5_COTIJA_1"
    fetch reads/cotija "$URL_COTIJA_2" "$(basename "$URL_COTIJA_2")" "$SIZE_COTIJA_2" "$SAMPLE_PIN_COTIJA_2" SAMPLE_PIN_COTIJA_2 "$MD5_COTIJA_2"
    cut_reads reads/cotija cotija 1 "$SAMPLE_PIN_COTIJA_ALL_1" SAMPLE_PIN_COTIJA_ALL_1 "$N_READS_COTIJA"
    cut_reads reads/cotija cotija 2 "$SAMPLE_PIN_COTIJA_ALL_2" SAMPLE_PIN_COTIJA_ALL_2 "$N_READS_COTIJA"
    check_mates reads/cotija cotija "$N_READS_COTIJA"
fi
df -h "$DATA" 2>/dev/null | tail -1 || true
log "done: $WHAT"
