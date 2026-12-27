<!-- SPDX-License-Identifier: Apache-2.0 -->
# About this copy

ReadRacer is developed in a private repository together with other cores. This directory was made from one commit of it by a script, without the history.

**Replaced, everywhere, evidence included:** user and host names, paths, private network addresses, card serial numbers, time zones, the board lock's variable (`KM_BOARD_LOCK_FD`), links to work sessions, and the names and command
lines of unrelated jobs that shared the host. `labhost` is the measuring host, `CARD0` the card that was measured, `CARD1` another card, `/path/to/readracer` this directory;
in comments and in the evidence `cores/kmer` is this directory too.
No measured number was changed. sha256 values quoted for *evidence or source files* may therefore not match the files here; those of bitstreams, indexes, reads and
outputs do. The RTL differs from the measured bitstream's source in comments only.

**Left out:** the internal plans (`PLAN*.md`), most of the raw evidence (Vivado reports, intermediate runs, samples of what else ran on the host) and the bitstream.
A text that cites a path missing here refers to such a record or to another core. Kept is what the README's figures, the tests and `sw/reproduce.sh` need, and the records behind the headline.

**Reading the texts:** "ruling K-26", "G1-11" and the like are numbered decisions of the project's log. "The owner" is the author, who runs the lab.
"The lab's working rules" are its rules for sharing cards and hosts.

**To run it:** put the directory under git first (`git init && git add -A && git commit -m import`): the scripts record the commit. The build scripts expect the host name `labhost`; set
`KM_BUILD_HOST` to yours. A card session also needs `KM_JTAG_SERIAL` and the helpers named in the README, "On a card". `sw/big/session.sh` is the whole-sample session as the lab ran it; it needs the lab's job scheduler and board tools.
