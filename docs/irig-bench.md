# IRIG-B on the FPGA: bench procedure

FPGA bring-up only. The decoder is `examples/irig_b.py`. On the FPGA a second
machine generates the IRIG-B it decodes, so no time source is needed.

**Goal:** LOCK comes on, and PPS rises at the start of every IRIG-B frame,
a fixed delay after the generated edge, once a second.

## What has been checked before the bench

- `python3 scripts/stt_build.py examples/irig_b.py --rtl --board`: the
  decoder on the model, the RTL and the demo-board loader, against an
  IRIG-B source written in the example. It locks, PPS rises 2 clocks after
  every frame's Pr edge, and the host decodes the time across midnight into
  a new year. One corrupted marker drops LOCK, and the decoder re-acquires
  without help.
- `make fpga-irig-sim`: the whole FPGA design below, for about 3.3 s of
  IRIG-B.

## 1. Build

Nothing changes in the clocking: this runs at the original **15.625 MHz**.

```
python3 scripts/gen_fpga_rom.py --program irig_b --nsm 2 -o rtl2/stt_rom.vh
```

Synthesis option `-verilog_define STT_NSM=2`. Sources from
`scripts/fpga_sources.tcl`. Put the tracked ROM back afterwards with
`git checkout rtl2/stt_rom.vh`.

What runs:

- **machine 0: IRIG-B generator.** `stt_ethfeed` streams it one symbol code
  per bit, a fixed frame for 2026 day 365 23:59:58, over and over. The chip
  has no adder to count seconds, and the decoder does not need it to.
- **machine 1: the decoder**, exactly the program in `examples/irig_b.py`.
  It reads the generator through the `uio[0]` pad, so no wire is needed.

| Pmod JA pin | signal |
|---|---|
| 1 | the generated IRIG-B (100 pulses a second, 2/5/8 ms wide) |
| 2 | PPS from the decoder (4.5 ms wide, once a second) |
| 3 | LOCK |
| 4 | host-port data out (ignore) |
| 5 | ground |

## 2. What should happen

| what | means |
|---|---|
| green LED off for about 1 s after reset, then on | the LED is LOCK: the decoder found two markers in a row (P0, Pr) |
| logic analyzer, JA1 | 100 pulses a second; every tenth is 8 ms wide, and two 8 ms pulses in a row once a second |
| logic analyzer, JA2 | one pulse a second, its rising edge right on the rising edge of the frame-start pulse on JA1 |

At 12 MS/s the analyzer resolves 83 ns, and the decoder's delay is a few
clocks of 64 ns, so the PPS edge should appear within one or two samples
of the JA1 edge. The width of each JA1 pulse classifies it: 2 ms is a 0, 5 ms
a 1, 8 ms a marker.

## 3. If it does not work

- **LED never comes on:** check JA1 first. No pulses means the generator or
  the feeder is stuck. Pulses whose widths are not 2, 5 and 8 ms mean the
  clock is not 15.625 MHz.
- **LED on, no PPS:** the decoder is locked but not predicting the frame
  start. Capture JA1 and JA2 over several seconds and count the markers
  between pulses.

## What a pass shows, and what it does not

A pass shows the decoder program finding the frame structure in a real
signal on silicon-like hardware and producing a PPS edge a fixed few clocks
after each frame start. It does not show decoding of a real IRIG-B source:
the generator here is ours, and so is the decoder's reading of the format.
The decoded time goes to the host FIFO, which nothing reads on the FPGA. The
model and RTL runs check the decoded time.
