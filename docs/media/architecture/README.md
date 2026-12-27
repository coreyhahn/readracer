<!-- SPDX-License-Identifier: Apache-2.0 -->
# A read's path through ReadRacer

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="read_path_narrow_dark.svg">
  <source media="(max-width: 600px)" srcset="read_path_narrow_light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="read_path_dark.svg">
  <img src="read_path_light.svg" width="100%" alt="A read's path through ReadRacer: reads go from the host over PCIe into the FPGA's input ring, through 16 lanes that cut and hash them, 4 lookup engines that search a 16 GB table on four DDR4 channels, and 8 vote engines; the result returns to the host. The transfer to the card limits the speed today.">
</picture>

1. **Send.** The host computer reads the DNA reads from a FASTQ file, packs two letters into each byte and sends them to the card over PCIe. With the 16 GB index this transfer
   is what limits the speed today: in our 8-million-pair measurement the FPGA waited for input 47 % of its time.
2. **Wait in line.** The reads land in a 2 MiB ring buffer inside the FPGA, which hands each one to the least busy of 16 identical lanes.
3. **Cut and hash.** The lane slides along the read, looks at every stretch of 35 letters (a k-mer), picks one 31-letter piece to stand for it (its minimizer) and turns that piece into a
   number (a hash); neighbours that share a minimizer share one lookup.
4. **Look up.** The hash says where in Kraken 2's 16 GB table to look, and so which of the four memory channels to ask; up to 256 lookups are under way at once, and each answer names a
   taxon (a species or a larger group) or says "not found".
5. **Vote.** The lane counts how many k-mers point to each taxon, and one of 8 vote engines picks the taxon whose path up the taxonomy tree collects the most votes; if several tie, it
   takes their closest common ancestor.
6. **Return.** The results go back to the host in the order the reads came, and the host writes one line for each read pair.

**What the figure leaves out.** The answers of step 4 go back to the lane the read is in, which counts them; the figure draws the arrow straight to the vote. The very rare read with more than
8 different taxa is finished by the host. With the small (0.66 GB) index the memory is the limit, not the transfer.

## Where each box is in the RTL

Files are in `rtl/` of this core. `km_top.sv` connects all of them except `km_buf.sv`, which stands between it and PCIe.

| Box | RTL |
|---|---|
| 1 Host, PCIe | `sw/host/` (no RTL); the PCIe block is AMD's XDMA IP, set up in `synth/scripts/create_project.tcl` |
| 2 Input ring | `km_buf.sv`, `km_buf_ram.sv`; handing out to the lanes: `km_unpack.sv`, `km_dispatch.sv` |
| 3 Cut and hash, 16 lanes | `km_lane.sv` with `km_lbuf.sv`, `km_scan.sv`, `km_events.sv`, `km_hash.sv` (`km_mulc64.sv`), `km_tokq.sv` |
| 4 Look up, 4 engines | place in the table and channel: `km_home.sv`, `km_net.sv`; reading and comparing: `km_probe.sv`; the DDR4 controllers are AMD's IP |
| 5 Vote, 8 engines | counting, in the lane: `km_replay.sv`; the vote: `km_vote.sv`; the tree: `km_parent_ram.sv` |
| 6 Output ring | order and packing: `km_rec.sv`; the ring: `km_buf.sv`, `km_buf_ram.sv` |

## Where each number is from

| Number | Source | Label |
|---|---|---|
| 47 % waiting for input | `evidence/gate3/figures/figures.md`, "Counters", `IN_STARVE`: median 46.8 % (35.0–47.7 %) of the engine window, `hmp_mock` first 8,000,000 pairs, Standard-16 index, three passes | silicon |
| The transfer is the cause on that run | the same file, "What bound the engine window"; bring-up test of the transfers: `evidence/gate3/feed/README.md` (its rates are not published figures). Why a transfer takes that long is not measured | derived from silicon |
| 250 MHz | the same file, "Sessions": 250.003 MHz measured | silicon |
| 32 host threads, 8 vote engines, 256 lookups in flight | the same file, "Sessions"; `km_pkg.sv`: `NV` 8, `KCTX` 64 for each of `NCH` 4 channels | silicon; RTL |
| 16 lanes, 4 lookup engines, 35 and 31 letters, 8 taxa | `km_pkg.sv`: `NL`, `NCH`, `K`, `L`, `T_MAX` | RTL |
| Rings of 2 MiB and 1 MiB | `km_buf.sv`: `IN_LG` 16 and `OUT_LG` 15, in beats of 32 bytes | RTL |
| PCIe Gen3 x8 | `synth/scripts/create_project.tcl`: X8, 8.0 GT/s | build script |
| 16 GB table | `evidence/gate0/formats/index_main_fields.txt`: `hash.k2d`, 16,000,000,032 bytes | file size |
| Small index: limited by the memory | the core's `README.md`, "What limits the rate": 96.9 % of the measured DDR4 rate | silicon |

## Files

| File | Use |
|---|---|
| `read_path_light.svg`, `read_path_dark.svg` | wide figure, one for each theme |
| `read_path_narrow_light.svg`, `read_path_narrow_dark.svg` | the same content top to bottom, for phones |
| `read_path.png` | the wide light figure, 1200 px wide |
| `make_figure.py` | writes the four SVGs; `--png` renders the PNG (needs Chrome or Chromium); `--check` fails when an SVG or the PNG is not what the script draws. It does not check the numbers: the table above does not feed the script |
