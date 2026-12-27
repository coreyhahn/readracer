#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Self-test of sw/fetch_data.sh's checks that run on no real download (final fix wave: parked W1, W6, and the link mode
# of README "Reproduce" step 1). Everything is made in a mktemp directory (removed afterwards); nothing is downloaded.
#   check_tar_members: a good archive passes; a corrupt gzip (tar -t fails), an empty archive, a symlink member and a
#                      ".." member are refused (W1: a failing listing used to pass the member checks)
#   check_archive_md5: the archive's own line in the publisher's md5 list is checked (W6); a wrong md5, a missing line
#                      and two lines are refused
#   size_of:           a file's size follows a symlink (the linked data of the link mode)
#   link SRC:          every pinned input is symlinked into an empty KM_DATA; a second link, a SRC missing a file and
#                      SRC = this data/ are refused
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; S="$HERE/fetch_data.sh"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
FAIL=0; ok() { echo "PASS  $1"; }; bad() { echo "FAIL  $1"; FAIL=1; }
expect() { [ "$2" = "$3" ] && ok "$1 ($3)" || bad "$1: got '$2', expected '$3'"; }
t() { KM_DATA="$T/data" bash "$S" "$@" > "$T/out" 2>&1; echo $?; }

mkdir -p "$T/a/sub"; echo x > "$T/a/sub/f.txt"
tar -czf "$T/good.tar.gz" -C "$T/a" sub
expect "tar: a regular archive passes" "$(t --test-only check_tar_members "$T/good.tar.gz" "$T/good.members")" 0
head -c 40 "$T/good.tar.gz" > "$T/corrupt.tar.gz"
expect "tar: a corrupt gzip (tar -t fails) is refused" "$(t --test-only check_tar_members "$T/corrupt.tar.gz" "$T/c.members")" 1
grep -q 'cannot list' "$T/out" && ok "tar: the failed listing is named" || bad "tar: no 'cannot list' message: $(cat "$T/out")"
mkdir "$T/empty"; tar -czf "$T/empty.tar.gz" -C "$T/empty" --files-from /dev/null
expect "tar: an archive with no member is refused" "$(t --test-only check_tar_members "$T/empty.tar.gz" "$T/e.members")" 1
ln -s /etc/passwd "$T/a/sub/link"; tar -czf "$T/link.tar.gz" -C "$T/a" sub; rm "$T/a/sub/link"
expect "tar: a symlink member is refused" "$(t --test-only check_tar_members "$T/link.tar.gz" "$T/l.members")" 1
tar -czf "$T/dotdot.tar.gz" -C "$T/a" --transform 's,^sub,../sub,' sub 2>/dev/null
expect "tar: a .. member is refused" "$(t --test-only check_tar_members "$T/dotdot.tar.gz" "$T/d.members")" 1

m="$(md5sum "$T/good.tar.gz" | cut -d' ' -f1)"
printf '0123456789abcdef0123456789abcdef  hash.k2d\n%s  good.tar.gz\n' "$m" > "$T/list.md5"
expect "md5: the archive's own line matches" "$(t --test-only check_archive_md5 "$T" good.tar.gz "$T/list.md5")" 0
printf '00000000000000000000000000000000  good.tar.gz\n' > "$T/wrong.md5"
expect "md5: a wrong md5 is refused" "$(t --test-only check_archive_md5 "$T" good.tar.gz "$T/wrong.md5")" 1
printf '0123456789abcdef0123456789abcdef  hash.k2d\n' > "$T/none.md5"
expect "md5: no line for the archive is refused" "$(t --test-only check_archive_md5 "$T" good.tar.gz "$T/none.md5")" 1
printf '%s  good.tar.gz\n%s  good.tar.gz\n' "$m" "$m" > "$T/two.md5"
expect "md5: two lines for the archive are refused" "$(t --test-only check_archive_md5 "$T" good.tar.gz "$T/two.md5")" 1

# the size check follows a symlink (found by the reproduction of 2026-11-27: a linked archive read as its 90-byte link)
printf '12345' > "$T/five.bin"; ln -s "$T/five.bin" "$T/five.link"
expect "size: a linked file has its target's size" "$(KM_DATA="$T/data" bash "$S" --test-only size_of "$T/five.link" 2>&1)" 5

# link: a fake source data/ holding every pinned input (empty files; the db/ directories)
SRC="$T/src"
for r in index_main/k2_standard_16_GB_20261022.tar.gz index_main/standard_16_GB.md5 \
         index_small/k2_viral_20261022.tar.gz index_small/viral.md5 \
         reads/hmp_mock/SRR2822457_1.fastq.gz reads/hmp_mock/SRR2822457_2.fastq.gz \
         reads/hmp_mock/hmp_mock_1000000_1.fastq reads/hmp_mock/hmp_mock_1000000_2.fastq \
         reads/hmp_mock/hmp_mock_8000000_1.fastq reads/hmp_mock/hmp_mock_8000000_2.fastq \
         reads/zymo_mock/ERR10162502_1.fastq.gz reads/zymo_mock/ERR10162502_2.fastq.gz \
         reads/zymo_mock/zymo_mock_1000000_1.fastq reads/zymo_mock/zymo_mock_1000000_2.fastq; do
    mkdir -p "$SRC/$(dirname "$r")"; : > "$SRC/$r"; done
mkdir -p "$SRC/index_main/db" "$SRC/index_small/db"
before="$(cd "$SRC" && find . | sort | sha256sum)"
expect "link: exit" "$(t link "$SRC")" 0
expect "link: 16 symlinks made" "$(find "$T/data" -type l | wc -l)" 16
[ "$(readlink "$T/data/index_main/db")" = "$SRC/index_main/db" ] && ok "link: db/ is a directory link into SRC" || bad "link: db/ link wrong"
expect "link: SRC unchanged" "$(cd "$SRC" && find . | sort | sha256sum)" "$before"
expect "link: a second link into the same data/ is refused" "$(t link "$SRC")" 2
rm -rf "$T/data"; rm "$SRC/reads/zymo_mock/zymo_mock_1000000_2.fastq"
expect "link: a SRC missing a pinned file is refused" "$(t link "$SRC")" 1
mkdir -p "$T/data"
expect "link: SRC = this data/ is refused" "$(t link "$T/data")" 2
[ "$FAIL" -eq 0 ] && echo "ALL PASS" || echo "FAILED"; exit "$FAIL"
