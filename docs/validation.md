# What is validated, and how

Evidence, not argument. Why the design is shaped the way it is lives in
`docs/writeup.md` and `docs/row-format-decision.md`; this file records only
what has been shown, by what means, and what has not.

**This is a living file.** Rows move from *Not validated* upward as evidence
arrives. **The method column is never upgraded without a new artifact** — a
claim does not become `hardware` because hardware would obviously agree, and
it does not become `formal` because a test passes. If the artifact named in a
row cannot be run, the row is wrong and should move down.

`method` is one of exactly:

| | |
|---|---|
| `hardware` | ran on a Digilent Cora Z7-07S |
| `simulation` | Python models and/or RTL testbenches only |
| `formal` | proved by SymbiYosys |
| `gate-level` | post-synthesis or SDF-annotated netlist |
| `signoff` | LibreLane DRC / LVS / STA on the hardened design |

## How to read the hardware rows

**No instrument capture is stored in this repository.** The hardware rows are
reproducible as a *procedure* — regenerate the ROM, rebuild the bitstream,
flash, observe — and the outcome was read off the board by the operator. There
is no scope trace, logic-analyser capture or serial log committed anywhere, so
a reader cannot re-derive these from the repo alone the way they can the other
four methods. Dates are when the result was reported, anchored to the commit
that carried the code, not a timestamp from an instrument.

That is a real weakness in this table and it is stated rather than hidden. The
fix, when it matters, is to capture something — a terminal log for UART, a
counter read back over the host port — and commit it.

---

# Validated

## hardware

| claim | evidence | date |
|---|---|---|
| The loader brings the chip up from reset with no host: program, configuration and pin-assignment chains, then `run`. One machine. | `python3 scripts/gen_fpga_rom.py --program blink --div 8 -o rtl2/stt_rom.vh`, build, flash; the LED blinks at 1.00 Hz (P = 65535, counter reload 119). Simulated first by `rtl2/tb/tb_fpga_blink.v`. Code: `5891182` | 2026-09-20 |
| A machine drives a pin through the iomux on a live clock, at a rate set by the timer. | Same as above — the blink IS the timer and the pin path. | 2026-09-20 |
| UART TX at 9600 baud into a CP2102 USB-TTL adapter, framing correct against hardware nobody here wrote. | `--program uart_tx --div 8`; P = 1628, 9597.67 baud (−0.0243%), `0x55` continuous on `uo_out[0]`. Simulated first by `rtl2/tb/tb_fpga_uart.v`. Code: `9701b13` | 2026-09-21 |
| UART TX into UART RX on two machines, both wiring routes: internal, and through a jumper across real pads. Exercises `STT_NSM = 2`, the loader walking two machines, the 74-bit pin chain, and the §8.3 input synchronizer. | `--program loopback --nsm 2 --div 8`; byte `0x47`; LED toggles once per 256 correct bytes via `stt_hostread.v` reading machine 1's RX FIFO over §11.2. Simulated first by `rtl2/tb/tb_fpga_loopback.v`. Code: `e5eff5b` | 2026-09-21 |
| USB LS token TX into token RX on two machines, both routes. First physical exercise of the **pair slot** (§7 code 3), **NRZI** both directions, the **self-loopback through a `uio` pin**, and the §11.2 host **write** path. | `--program usb_loopback --nsm 2 --div 8`; P = 10 (1.5625 Mbit/s), token PID `0x2D` field `0x03A` CRC5 `0x16`. Simulated first by `rtl2/tb/tb_fpga_usb.v`. Code: `9116bf6` | 2026-09-23 |
| A machine can read its own output back through a `uio` pad, with no board wire. | `tb_fpga_usb.v` asserts `uio_oe[1] = 1` and the decode works; confirmed on hardware by the USB row above. This is what makes the USB receiver something the ASIC could run. | 2026-09-23 |
| **D+ and D− are genuinely complementary, and end the packet in SE0.** Both halves transition together throughout, and both go low at the end. | Saleae Logic at 12 MS/s on the running `usb_loopback` bitstream, `STT_NSM=2`, `LOOPBACK_INTERNAL=0`, external JA1→JB1 jumper. D+ on JA1, D− on JA2 (analyzer channels D0 and D3). ![USB D+/D− captured on a logic analyzer](img/usb-pair-la.png) `docs/img/usb-pair-la.png` | 2026-09-25 |
| **The inter-packet idle gap is real and visible**, not just a model requirement: a packet burst followed by a long quiet interval. | Same capture. The receiver's end-of-packet rule is a run of ones longer than stuffing permits, so the gap is what lets it resync (`SPEC.md` §16.2). | 2026-09-25 |
| **The bit period is in the USB low-speed region**, measured on the wire rather than inferred from the configuration. | Same capture: 667 ns reported per bit. **Read this with its resolution.** At 12 MS/s one sample is 83.33 ns, so a single bit interval is resolved to ±13%, and 667 ns is exactly 8 samples. The configured period is **640 ns** — P = 10 at 15.625 MHz, 1.5625 Mbps — and the capture cannot distinguish 640 ns from 667 ns. What it establishes is the order: sub-microsecond bits at roughly USB LS rate. It does **not** establish 1.5 Mbps; see the *not validated* row below. | 2026-09-25 |

## signoff

### 8x4 through the stock Tiny Tapeout flow -- the submission route

`src/` (flip-flop instruction memory, no macros, no custom PDN) hardened by
the template's own GitHub Actions (`tt-gds-action@ttihp27a`), 8x4 tiles.

| claim | evidence | date |
|---|---|---|
| GDS builds, **Tiny Tapeout precheck passes**, and the template test passes on the gate-level netlist, all in the official CI | GitHub Actions run 52409213739 at `5d182c3` (50 MHz config): jobs `gds`, `precheck`, `gl_test` success. (`viewer` fails: GitHub Pages is not enabled on the repo.) | 2026-12-29 |
| At 50 MHz, a LOCAL rebuild misses setup at the slow corner by 0.665 ns (6 paths); typical +6.92 ns; hold met everywhere; 64% utilization | `src/runs/flop50`, `55-openroad-stapostpnr/summary.rpt`. LibreLane fails a run only on typical-corner setup by default, which is why CI passed; `clock_hz` was therefore set to 45 MHz. **Caveat found 2026-12-31:** this local rebuild used `SYNTH_STRATEGY` `AREA 0`, where the CI flow uses `DELAY 4` (row below), so it is not the CI implementation. CI's own 50 MHz build, read at every corner, is the row after next. | 2026-12-29 |
| 45 MHz, LOCAL rebuild (area-oriented synthesis): setup +1.63 ns slow, +9.15 typ, +12.09 fast; hold +0.108 ns; router DRC, Magic DRC, LVS and antenna all 0; 64.2% utilization, 90,249 instances | `SYNTH_STRATEGY` `AREA 0`, LibreLane 3.1.0.dev3, `src/runs/flop45`, `final/metrics.json` and `55-openroad-stapostpnr/summary.rpt`. KLayout DRC is off in the template's flow config; precheck runs it. 20 max-slew violations at the slow corner, not analysed. | 2026-12-29 |
| **The 45 MHz configuration passes the official CI**: GDS builds, Tiny Tapeout precheck passes, gate-level test passes | GitHub Actions run 52442146024 at `25784eb` (`CLOCK_PERIOD` 22.222): jobs `gds`, `precheck`, `gl_test` success. (`viewer` fails: GitHub Pages is not enabled.) | 2026-12-29 |
| **The CI build -- what Tiny Tapeout fabricates -- closes every corner at 45 MHz with wide setup margin**: setup **+5.89 ns** slow, +11.27 typ, +13.47 fast; hold +0.593 slow, +0.272 typ, **+0.046 ns fast** (the worst); 0 setup or hold violations; 11 max-slew (slow corner) and 3 max-cap violations; router DRC, Magic DRC, LVS, antenna 0; 71.9% utilization, 101,356 instances | GitHub Actions run 52876960329 at `a7d4d39` (`src/` identical to `25784eb`), artifact `GDS_logs`: `runs/wokwi/56-openroad-stapostpnr/summary.rpt` and `final/metrics.json`. `resolved.json`: LibreLane 3.1.0, `SYNTH_STRATEGY` `DELAY 4`, corners nom fast/slow/typ. The gap to the local row above is the synthesis strategy | 2026-12-31 |
| **CI's flow also closes 50 MHz at every corner**: setup +3.82 ns slow, +9.54 typ, +11.71 fast; hold +0.595 slow, +0.246 typ, **+0.017 ns fast**; 0 violations; 8 max-slew, 2 max-cap; DRC, LVS, antenna 0; 71.9%, 101,354 instances. **Not submitted:** the 45 MHz build's hold margin is wider (+0.046 ns), and hold does not improve with a slower clock | GitHub Actions run 53030562868 on branch `try-50mhz` (commit 15482cd: `CLOCK_PERIOD` 20, `clock_hz` 50000000, nothing else), gds, precheck, gl_test and viewer all success; artifact `GDS_logs`, `56-openroad-stapostpnr/summary.rpt`, `final/metrics.json`, `resolved.json` (`CLOCK_PERIOD` 20, `SYNTH_STRATEGY` `DELAY 4`, LibreLane 3.1.0) | 2026-12-31 |

### 8x4, CFGMEM macros, Tiny Tapeout's pin template, 40 MHz -- the alternative

This is not what the CI builds: it needs the CFGMEM macro views and the
`Project.ExtendPowerStripes` PDN step (floorplan/README.md), and would be
submitted through `tt-gds-action/custom_gds`. It is kept because it is
measured and because it uses 46% of the die where the flip-flop memory uses
64%.

All from `floorplan/runs/full_8x4_5_tt40` (gitignored; reproduce with
`cd floorplan && TILES=8x4 NSMS=5 TAG=_tt40 CLOCK_NS=25 bash full.sh`): five
machines, ten CFGMEM macros, `FP_DEF_TEMPLATE` = Tiny Tapeout's
`tt_block_8x4_pgvdd.def`, LibreLane 3.1.0.dev3, RTL at `1b9a926` (with the
§11.2 host-port fix).

| claim | evidence | date |
|---|---|---|
| Zero DRC (three checkers), zero LVS errors, zero antenna violations | `route__drc_errors` 0, `magic__drc_error__count` 0, `klayout__drc_error__count` 0, `design__lvs_error__count` 0, `antenna__violating__nets` 0 | 2026-12-28 |
| Setup met at 40 MHz at the slow corner, +2.99 ns; hold met, +0.090 ns | `timing__setup__ws__corner:nom_slow_1p08V_125C` 2.9906, `timing__hold__ws` 0.0905; `CLOCK_PERIOD` 25 | 2026-12-28 |
| 50 MHz is missed by 2.20 ns with the pin template | Same flow, `CLOCK_NS` 20: `runs/full_8x4_5_ttpins`, setup −2.2025. The earlier +2.41 ns at 50 MHz (`runs/full_8x4_5`) used LibreLane's own pin placement, which precheck would reject. | 2026-12-28 |
| IR drop 0.02% | `Worstcase IR drop: 1.83e-04 V` / `1.80e-04 V` | 2026-12-28 |
| **Passes Tiny Tapeout precheck** | `tt-support-tools` `precheck/precheck.py --tech ihp-sg13cmos5l` on `final/gds`, `final/lef`, `final/nl` of this run: every check passes (KLayout SG13CMOS5L DRC, pin label, zero area, top name, forbidden layers, prBoundary, pins, cell names, Verilog syntax). Run locally, not by the GitHub action. | 2026-12-28 |
| The template test passes on this netlist | `python test/run_local.py --gl floorplan/runs/full_8x4_5_tt40/final/nl/tt_um_stt.nl.v`: two machines loaded through the pins, a link and a fractional period, 7/7 bytes. CFGMEM_IHP16 is its behavioural model (`rtl2/cfgmem_ihp16_model.v`). | 2026-12-28 |

Not yet established: max-slew (82) and max-cap (17) violations are reported
and not analysed; max-fanout 633, of which 320 are the macro's own (see 6x4
below).

### 6x4 (superseded die size)

All from `floorplan/runs/RUN_2026-09-18_00-21-34`, five machines, format D,
top `tt_um_stt`. **The run directory is gitignored** (`floorplan/runs/`), so
the artifact is the flow, not a committed report: `floorplan/run.sh`, with
`floorplan/gen_config.py` for the configuration.

| claim | evidence | date |
|---|---|---|
| Zero DRC, three independent checkers | `final/metrics.json`: `magic__drc_error__count` 0, `klayout__drc_error__count` 0, `route__drc_errors` 0 | 2026-09-18 |
| Zero LVS errors | `design__lvs_error__count` 0 | 2026-09-18 |
| Zero antenna violations | `antenna__violating__nets` 0, `antenna__violating__pins` 0 | 2026-09-18 |
| 59.35% instance utilization at five machines | `design__instance__utilization` 0.593477 | 2026-09-18 |
| Setup −2.1997 ns at the slow corner; hold met at every corner | `timing__setup__ws__corner:nom_slow_1p08V_125C` −2.1996929, `timing__hold__ws` +0.108 (fast) | 2026-09-18 |
| Worst-case IR drop 0.02% on both power nets | **Not from the run above** — that run logs `Skipping step 'IR Drop Report'`. From sibling runs `RUN_2026-09-18_00-08-09`, `_00-56-22` and `RUN_2026-09-19_12-33-14`, which report `Worstcase IR drop: 1.92e-04 V` on the power net and `2.39e-04 V` on ground, both 0.02%. Those runs match the signed-off one on setup WS (−2.1996929), utilization (0.593477) and LVS (0), so it is the same configuration — but it is a **different run**, and the distinction is recorded because conflating runs is a mistake this project has already made (`writeup.md` §4.3 entry 8). | 2026-09-18 |

## gate-level

| claim | evidence | date |
|---|---|---|
| Inter-pin skew, SDF back-annotated on the signed-off netlist, both corners, every pair separately. Worst 0.707 ns at the slow corner. | `cd rtl2 && python3 tb/run_skew.py typ slow`, via `rtl2/sdf/prep_sdf.py`. Numbers and per-pair table in `docs/skew-report.md`. | 2026-09-19 |
| The measurement instrument can represent a non-zero answer — clock-to-output 2660–3367 ps slow, 1636–2087 ps typ, and `test_skew.py` fails if any pin reads zero. | `rtl2/tb/test_skew.py`; the assertion is in the file. | 2026-09-19 |
| Formal code does not reach synthesis: no `$assert`, `$assume`, `$anyseq`, `$anyconst`, `$live` or `$cover` cells in the production netlist. | `rtl2/formal/check_synth_clean.sh`, run by `make formal` | 2026-09-19 |
| The instruction memory holds what was shifted into it, through the TT boundary with the CFGMEM macros. | `make rtl2-imemload` (`rtl2/tb/test_imemload.py`), five programs | 2026-09-19 |

## formal

Engine is `abc pdr` (IC3), unbounded except where noted. **Every property
ships with a deliberate break that must fail**, and `rtl2/formal/run_formal.sh`
fails if a break passes. 32 tasks, listed in `rtl2/formal/tasks.txt`.

| claim | evidence | date |
|---|---|---|
| P1 — the branch resolver agrees with SPEC §5 for every mode, target, row and test outcome | `make formal`, tasks `p1`; breaks `p1_break_ret`, `p1_break_skip` | 2026-09-19 |
| P2 — action groups are mutually exclusive for every one of the 2³² row words | task `p2`; break `p2_break` | 2026-09-19 |
| P3 — every row word decodes to defined behaviour: in-range selects, unassigned test codes never pass, one slot written, no-ops write nothing, a non-firing row changes no state | tasks `p3_a`…`p3_e`; breaks `p3_b_break`…`p3_e_break` | 2026-09-19 |
| P4 — a FIFO's flags always match what it holds; overflow and underflow are no-ops; sticky flags never clear | tasks `p4_a`…`p4_d`; breaks `p4_break_full`, `p4_break_ovwr`, `p4_break_sticky` | 2026-09-19 |
| P5 — the timer is true on exactly one cycle in P: **PROVED for every P at `TIMER_W = 8`**, **BOUNDED to depth 80 at the real `TIMER_W = 16`** | tasks `p5_lemma`, `p5_a_w8`, `p5_b_w8`, `p5_c` (proved), `p5_a_bmc`, `p5_b_bmc` (bounded); breaks `p5_break_fire`, `p5_break_wrap`, `p5_break_period` | 2026-09-19 |

## simulation

`make check` runs all of these and exits non-zero on any failure.

| claim | evidence | date |
|---|---|---|
| The encoding is consistent across `spec/isa.json`, `isa_bench/`, `docs/SPEC.md` and `rtl2/stt_isa.vh` | `make spec-check`, `make rtl2-isa-check`: 60 encoding entries, 17 generated blocks | continuous |
| The encoding freeze holds — six programs, 84 rows, every packed word unchanged | `make check-freeze` (`isa_bench/freeze_check.py` against `golden_words.json`) | continuous |
| No inferred latches, in `rtl2` and up to `tt_um_stt` | `make rtl2-latch`, `make rtl2-latch-tt` | continuous |
| Mutation kill rate 89.1% over 350 mutants, gated at 85% and at the mutant count | `make check-mutation` (`isa_bench/mutate.py --gate`) | continuous |
| CAN 2.0A TX decodes against an independent CRC-15, and its receiver rejects corrupted frames | `make check-can` | continuous |
| The pin-assignment builder rejects six classes of unusable assignment **and accepts valid ones** | `make check-pinmap` | continuous |
| Configuration outside its stated range is rejected at construction, and every range edge accepted | `make check-config` (`isa_bench/config_check.py`) | continuous |
| The generated FPGA ROM matches the widths the RTL computes for its own shift registers | `make check-fpga-rom` (`scripts/check_fpga_rom.py`), with a self-test that a 5-bit mismatch is caught | continuous |
| The **tracked** `rtl2/stt_rom.vh` is byte-identical to what the generator produces now, so a Vivado build (which never runs the generator) sees the same localparams the testbenches do | `make check-rom-fresh` (`scripts/check_rom_fresh.py`): re-runs the `Reproduce with:` command from the file's own header and diffs. Verified in both directions -- deleting one localparam from the tracked file makes it fail | 2026-09-26 |
| `uart_rx` decodes at all 16 phases and tolerates ±8 cycles of jitter in a 32-cycle bit | `make check-phase` | continuous |
| USB LS receive decodes the reference transmitter, four packets including the all-ones field that forces stuffing; works at bit periods 9–32 | `make check-usb-rx` (`isa_bench/usb_rx_check.py`) | 2026-09-22 |
| Cycle-exact RTL-vs-model lockstep on every architectural register and FIFO operation; random programs; RTL mutation; the chip boundary at five machines | `make rtl2-full` — **not part of `make check`**; needs cocotb and a simulator | continuous |
| The FPGA SPI bring-up path carries a JEDEC ID end to end: machine 0 asserts CS, clocks out `9F`, clocks in three bytes and releases CS; `stt_hostread` relays each byte to machine 1, which prints all four over UART in order | `rtl2/tb/tb_fpga_spi.v` against `rtl2/tb/spi_flash_model.v`. **The flash model is ours**, so this validates the plumbing -- pin plan, CS idle-high, MISO released, bit order, the relay -- and says nothing about a real W25Q128JV. The UART check asserts the byte *sequence*; a break that forwards only the first byte of each transaction makes it fail | 2026-09-25 |
| **Minimum response latency is 2 core clock cycles** -- an externally driven edge to a driven output -- and it is the SPEC section 8.3 synchronizer plus one cycle per row between detection and drive | `make check-latency` (`isa_bench/latency_check.py`): measured off the recorded net history at 0, 1, 2 and 3 intervening rows, and the run fails if latency stops following SYNC + rows | 2026-10-06 |
| **The I2C target responds inside the master's window**: ACK on SDA 2 cycles after the eighth falling edge, at SCL periods 8, 16, 64 and 256 core cycles, with the margin shrinking but the latency constant | `make check-i2c-target` (`isa_bench/i2c_target_check.py`) against `devices.I2cController`. Negative tests both ways: one dead row before the drive leaves 1 cycle of setup and trips the window check, two dead rows miss the rising edge entirely so the master sees no ACK | 2026-10-06 |
| The I2C target ACKs its own address, NACKs others, takes a byte on a write, drives a byte on a read, and returns to idle on STOP so a later transaction still works | Same gate: three transactions back to back with a foreign address in the middle delivers the first and third only; a read followed by a write both succeed | 2026-10-06 |
| Our I2C master and our I2C target work machine to machine on one bus | Same gate, final check: two STT cores in one World sharing `sda`/`scl`, master status 0 (its own ACK check passed) and the target received 0x5A | 2026-10-06 |
| The I2C target mutation kill rate is 86.6% over 149 semantic mutants | Same gate, using `isa_bench/mutlib.py` -- the same corruption generator the main suite uses. The oracle is the whole transaction set including timing, so a mutant that carries the byte but ACKs late counts as killed | 2026-10-06 |
| The I2C target costs 31 encoded rows of the 32-row ceiling -- 30 written plus one trampoline | Same gate, taken from `rowformat.Format.encode`, not from the length of the row list | 2026-10-06 |
| Program sizes against the 32-row ceiling: uart_tx 5, uart_rx 8, spi 8, i²c 22, usb_tx 16, **usb_rx 24**, jtag 25, can 24 | built and counted from `isa_bench/programs.py`, `jtag_prog.py`, `can_prog.py` | 2026-09-22 |
| The UART detector runs cycle-exact against the models on the RTL (positive case: 12 frames of real UART, 4,904 cycles) | `make rtl2-test` now includes `uart_detect` (`rtl2/tb/run_tests.py`) | 2026-12-31 |
| **The protocol sniffer raises exactly the right flags in 12 scenarios**: UART at 230400/460800/921600 baud, 921600 ±2%, 115200 (none), I²C at 1 MHz, I²C carrying `0x00` (SPI-shaped), SPI at 5 MHz with 1- and 3-byte transfers, idle, a free-running clock, random edges | `python3 scripts/stt_build.py examples/sniffer.py --rtl --board` (part of `make examples-rtl`): model, RTL, and the board loader against the RTL. The I²C-as-SPI and noise scenarios each failed an earlier version of the detectors before the rule that fixed them was added | 2026-12-31 |
| The sniffer has no false positives on random edges: 100 runs of 20,000 clocks, both wires toggling at random intervals of 3-120 clocks | Model only, a one-off script (not in the repository). An earlier version had 1-12% per run; the double-sampled UART and continuous-CS SPI rules removed them | 2026-12-31 |
| **A/B feeds: B trails A by one constant number of clocks on every frame** -- 31 clocks at 50 MHz, 3 bit-times of 10 plus 1 -- with one value each for in-burst spacing (102) and burst-to-burst spacing (306), bytes identical on both lines | `examples/ab_feeds.py --rtl --board`. `check()` fails unless each is a single value; it did fail on the first version, whose skew grew by 29 clocks per burst. At 45 MHz on the model: 28 clocks | 2026-12-31 |
| **IRIG-B: a 30-row receiver locks onto the frame and raises PPS 2 clocks after every second's start edge**, and the host decodes the time (2026 day 365 23:59:59 -> 2027 day 1 00:00:01, across midnight and the year) | `examples/irig_b.py --rtl --board` at 500 kHz (an IRIG-B second is 45M clocks at 45 MHz; only the timer period scales): `lock` joins mid-frame and locks at the first boundary; `glitch` corrupts one P0 -- one unconfirmed pulse, withdrawn by LOCK 7.5 ms later, two seconds without PPS, re-lock unaided. Model at 45 MHz, 166.5M cycles: the same 2-clock latency (44 ns) and decoded time. Negative: sampling at 6 ms decodes all-zero time and fails. `make fpga-irig-sim`: the whole FPGA design, a 16-row IRIG-B generator on machine 0 feeding the decoder on machine 1 through a uio pad, at 15.625 MHz for 3.3 s: LOCK at 1.0075 s, PPS on every later frame start, a constant 3 clocks after the generated edge, no stray pulses. The test source and the decoder are both written here from the format (Wikipedia's IRIG timecode article); no third-party IRIG-B source has been decoded | 2026-12-31 |
| **USB low speed, transmitter to receiver on one chip, at exactly 1.5 Mbit/s**: four token packets (SETUP, OUT, IN, and an all-ones field that forces stuffing) decoded from the wire by an independent receiver -- SYNC, PID check nibble, CRC5, un-stuffing, SE0 SE0 J -- every edge on the bit grid (0 clocks off at 45 MHz, at most 1 at 50 MHz), and machine 1's four received bytes correct | `examples/usb_ls.py --rtl --board` at 45 MHz (30 clocks a bit); model only at 50 MHz. The checker's CRC5 is its own and is self-tested against the USB CRC whitepaper's three vectors; one corrupted bit on the wire fails it (CRC5 BAD). D+ and the decoded-bit loopback return through uio pads, now modelled in `test/test_load.py` as on silicon | 2026-12-31 |
| **10BASE-T transmit: a 24-row program produces frames a 10BASE-T receiver accepts** -- preamble and delimiter, CRC-32 valid, every half-bit exactly 50 or 100 ns, end-of-frame idle positive for >= 250 ns -- and 100 ns link pulses exactly 16.000 ms apart | `examples/eth10_tx.py --rtl --board` at 40 MHz: an 83-byte frame, a minimum-size 72-byte frame whose last bit has the other polarity, and 33 ms of idle; model, RTL and board loader. `make fpga-eth-sim`: the whole FPGA design (loader, `stt_ethfeed`, chip) at 40 MHz, judged by the same receiver. The receiver caught a 75 ns half-bit at the end of the first version's frame (the end-of-frame decision came a clock late), fixed by unrolling the last bit of each byte | 2026-12-31 |
| **The latency probe switches exactly at its deadlines**: each of four monitors (20, 40, 80, 160 clocks) flags a response late if and only if latency >= its deadline, over 22 responses including latencies +/-2 clocks either side of every deadline | `examples/latency_probe.py --rtl --board`, with a simulated device under test that reacts to the chip (`device` in the kit). Negative: calibrated one clock off, `check()` fails and reports the offset it found | 2026-12-31 |

---

# Not validated

Each entry says what is missing, not why it is acceptable.

| claim | what exists | what is missing |
|---|---|---|
| **10BASE-T against a real receiver** | Simulation only: model, RTL, board loader, and the FPGA design, all judged by a receiver written here | No real NIC has seen a frame. Levels and waveform shape against the 802.3 template are unmeasured. Receive is not implemented. Frames come from an FPGA-side feeder; on the demo board the RP2040 cannot yet supply a byte every 3.2 us. Bench procedure: `docs/eth10-bench.md` |
| **SPI against a real device** | `bench.run_spi` against `devices.SpiTarget`, and an FPGA path (`rtl2/tb/tb_fpga_spi.v`) that reads a JEDEC ID and prints it -- both against models written here | **A bench attempt against a real W25Q128JV has been made and did not work**; the cause is not yet diagnosed, and nothing from the attempt is captured. The expected `EF 70 18` comes from the datasheet and is programmed into our own model, so the simulation cannot disconfirm it. This is the next validation step |
| **I²C against a real device** | `bench.run_i2c` against `devices.I2cTarget`, including clock stretching; and, in the other direction, `isa_bench/i2c_target_check.py` driving our I2C TARGET from `devices.I2cController` | Same — model only, no hardware. **Both device models are ours.** A passing run establishes that the target meets the ACK deadline and that the plumbing is right; it does NOT establish that our reading of the I2C specification is right, because the model was written from the same reading. Only a real I2C controller can disconfirm that. No FPGA plumbing exists for the target |
| **CAN against a real device** | `make check-can`: TX decoded by an independent CRC-15, RX rejects corrupted frames | Model only. CAN has never run on hardware, which also means its destuffing — the case §16.0 says is expensive — has no physical evidence |
| **`crc_lfsr16` and `bit_stuffer`** | Implemented, reachable through §9's reserved codes, exercised in simulation | **Never run on any hardware, in any form.** The USB work did not change this: the token uses the 5-bit per-machine CRC, and the receiver destuffs with the `c2` countdown, not the unit |
| **Exact USB low-speed rate (1.5 Mbps)** | The pair, NRZI, SE0 and an approximately-LS bit period are confirmed on a trace (above) | The design is configured at **1.5625 Mbps**, which is **+4.17%** against the 1.5 Mbps the standard specifies — and at 15.625 MHz no integer timer period hits 1.5 Mbps exactly (15.625 / 1.5 = 10.4167). The 12 MS/s capture resolves a single bit to ±13% and cannot tell the two apart. Nothing here has been checked against a real USB host or device, and +4.17% would be outside low-speed tolerance if it were |
| **Pair symmetry under fault** | The trace shows the pair complementary in normal operation, and `rtl2/tb/tb_fpga_usb.v` asserts it cycle by cycle in simulation | No negative case on hardware: a bitstream with a deliberate pair-slot fault has not been built and captured, so the trace shows the good case only |
| **More than two machines on hardware** | `STT_NSM = 2` has run; the signed-off ASIC design is five | Three, four and five machines have never been configured on the FPGA. The loader's per-machine walk is exercised at 2, not 5 |
| **Input-side setup and hold as a margin** | The UART and USB loopbacks prove inputs are sampled correctly at their bit rates | No measured number. Whether a pin a machine *reads* meets setup at the first synchronizer flop under real cell and routing delay is unmeasured; `docs/skew-report.md` §4 records it as not attempted. The loopbacks show it works, not by how much |
| **Inter-pin skew on inputs** | Output-to-output skew measured, both corners (`docs/skew-report.md`) | The input side is output-only in every measurement so far |
| **Timing closure at 50 MHz** | The submitted 8×4 build closes every corner at 45 MHz (*signoff* above); at 50 MHz its slow corner misses setup by 0.665 ns | Tiny Tapeout's usual 50 MHz is not met; `clock_hz` is 45 MHz. Recorded in `SPEC.md` §16 |
| **6×4 results at 8×4** | The 8×4 submission is hardened, signed off and prechecked (*signoff* above) | Results measured only on the earlier 6×4 macro layout -- inter-pin skew, the fanout split -- have not been re-measured on the 8×4 build |
| **Max slew, capacitance and fanout** | Counted: 48 slew, 13 cap, 622 fanout violations at signoff | Not clean, and not closed. The counts above are from `final/metrics.json`. The split attributed in `SPEC.md` §16 -- 320 of the fanout violations inside the vendored CFGMEM macro, 302 outside it -- is NOT re-verified here; only the 622 total is |
| **The ASIC itself** | Hardened, signed off, GDS produced | **Not fabricated.** Every `hardware` row above is FPGA. Nothing in this project has run on the taped-out part, because there is no taped-out part |
| **USB receive CRC5 checking in-program** | The CRC arrives as data in byte 3 and the host checks it | No test code reads the CRC register (§16.0), so the receiver cannot reach a verdict itself |
| **Host-attested hardware results** | The procedures in the `hardware` table above | No captured artifact — see *How to read the hardware rows* |
