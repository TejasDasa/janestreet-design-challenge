# Bench week: every hardware test, in order

FPGA bring-up. Everything here is prepared and simulated; the bench is for
running it. Each test lists the clock, the ROM, the wiring, what to capture,
the command that judges the capture, and what a pass is. Record results in
the table at the end and send me the captures; `validation.md` and the
writeup change only on what these show.

## Before the bench

- `git pull`, then confirm the simulations still pass: `make fpga-spi-sim`,
  `make fpga-example-sim`, `make fpga-eth-sim`, `make fpga-irig-sim`,
  `make bench-selftest`.
- **Tools.** Cora Z7-07S; the 8-channel 24 MHz logic analyzer with
  PulseView; a **3.3 V** USB-serial adapter (not 5 V: the FPGA pins are
  3.3 V); the W25Q128JV and a breakout module; an RJ45 breakout or a cut
  Ethernet cable, 47 Ω and 100 Ω resistors, 100 nF capacitors; a PC with an
  Ethernet port and Wireshark.
- **Rebuilding for each test.** Regenerate `rtl2/stt_rom.vh` with the test's
  command, set the synthesis define `-verilog_define STT_NSM=<n>`, and source
  `scripts/fpga_sources.tcl` (it now includes `stt_ethfeed.v` and
  `stt_responder.v`). Afterwards, `git checkout rtl2/stt_rom.vh` restores the
  tracked ROM.
- **Clock.** Everything runs at the Clocking Wizard's usual **15.625 MHz**
  except Ethernet (**40 MHz**) and the exact-rate USB test (**48 MHz**).
  Regenerate `clk_wiz_0` for those two, and set it back afterwards.
- **Reset** is the button on `btn_raw` (D20). Tests that say "start, then
  reset" need the capture running before the design starts.

## Capturing and checking

1. In PulseView, set 24 MHz and the test's duration, run, and (if the test
   says so) press reset.
2. **File > Export > Value Change Dump (VCD)**, saved as
   `C:\temp\pesync\bench\<test>.vcd`. VCD records only changes, so a
   5-second capture stays small. PulseView names the channels D0 to D7.
3. Run the check, for example:
   ```
   python3 scripts/bench_check.py irig /mnt/c/temp/pesync/bench/irig.vcd gen=D0 pps=D1 lock=D2
   ```
   It prints what it measured and PASS or FAIL. `bench_check.py` also reads
   CSV from PulseView or Saleae Logic.

At 24 MS/s one sample is 41.7 ns, so timing readings carry ±1 sample.

---

## T0. Smoke test: the UART bridge (30 min)

Checks the board and toolchain, and closes the bridge's "bench untested" row.

- Clock 15.625 MHz. ROM: the tracked `rtl2/stt_rom.vh` as committed
  (`uart_bridge`, 115200 baud both ways), `STT_NSM=2`.
- Wiring: adapter TXD → **JB1**, adapter RXD ← **JA2**, GND → JA5.
- In a terminal at 115200 8N1, type. **Pass:** every character comes back,
  and the LED flashes on traffic.
- Optional capture (D0 = JB1, D1 = JA2, 2 s while pasting a line):
  `bench_check.py uart t0.vcd rx=D0 --baud 115200`, then the same with
  `rx=D1`. The two byte lists must match.

## T1. IRIG-B (1 hour) — `docs/irig-bench.md`

- Clock 15.625 MHz. ROM:
  `python3 scripts/gen_fpga_rom.py --program irig_b --nsm 2 -o rtl2/stt_rom.vh`,
  `STT_NSM=2`. No wiring: the generator reaches the decoder through a pad.
- LA: D0 = JA1 (generated IRIG-B), D1 = JA2 (PPS), D2 = JA3 (LOCK), GND = JA5.
  Capture **5 s**: start, then reset.
- `bench_check.py irig t1.vcd gen=D0 pps=D1 lock=D2`
- **Pass:** pulse widths 2, 5 and 8 ms; every frame decodes as
  `2026 day 365 23:59:58` (the generator repeats one frame); LOCK rises
  once, about 1.01 s after reset; PPS on every frame start after lock, a
  constant **≈192 ns** (3 clocks, ±1 sample) after the generated edge; no
  stray PPS. The LED is LOCK: on after about a second.

## T2. SPI flash (2–4 hours)

Follow these in order. Stop at the first step that explains the failure,
and note what each step showed.

**A. The expected ID.** Read the part number printed on the flash and find
it in the datasheet's JEDEC ID table (instruction 9Fh). The memory-type byte
may differ between W25Q128JV variants. The ROM's default expectation is
`EF 70 18`; if your variant's is different, add `--jedec-mid 0x<that byte>`
to the commands below. Any `EF xx 18` means SPI works.

**B. The normal read.** Clock 15.625 MHz.
`python3 scripts/gen_fpga_rom.py --program spi_flash --nsm 2 -o rtl2/stt_rom.vh`,
`STT_NSM=2`. Wiring as in `docs/fpga-bringup.md`: JA1 → DI (pin 5), JA2 →
CLK (6), JA3 → /CS (1), JB1 ← DO (2), JA6 3V3 → VCC (8), /WP (3) and /HOLD
(7) to 3V3, GND → pin 4. Adapter RXD ← JA4 at 9600.
- The terminal prints four bytes, repeated: `FF EF xx 18` is a pass.
- LA: D0 = JA1 MOSI, D1 = JA2 SCK, D2 = JA3 /CS, D3 = JB1 MISO,
  D4 = JA4 UART. Capture 1 s.
  `bench_check.py spi t2b.vcd cs=D2 sck=D1 mosi=D0 miso=D3` and
  `bench_check.py uart t2b.vcd rx=D4 --baud 9600`.
- **Reading the SPI check:**
  - MOSI not `9F 00 00 00`, or /CS not low across all 32 clocks: the
    chip's side is wrong. Send me the capture.
  - MISO never changes: the flash is not answering. Check VCC, GND, /WP,
    /HOLD, and that /CS really reaches pin 1.
  - MISO changes but the bytes are wrong: timing. Go to step D.
  - The SPI check shows the right ID but the UART prints something else:
    the relay or the UART. Note the bytes.

**C. Loopback, no flash.** Disconnect the flash's DO from JB1 and jumper
**JA1 → JB1**.
`python3 scripts/gen_fpga_rom.py --program spi_flash --nsm 2 --spi-send 9F,A5,3C,0F --spi-loop -o rtl2/stt_rom.vh`.
**Pass:** the terminal prints `9F A5 3C 0F`. That proves the chip's SPI
receive path on hardware, independently of any flash. If it fails, the
fault is ours; if it passes and B fails, the fault is the flash side.

**D. Slower clock.** Repeat B with `--sck-div 256` (SCK 61 kHz instead of
244 kHz).

**E. The known-good part.** Repeat B with the breakout module.

## T3. Ethernet 10BASE-T (2–4 hours) — `docs/eth10-bench.md`

**Safety: connect only directly to a PC's Ethernet port. Never to a switch
or router, which may carry PoE power.**

- Clock **40 MHz** (regenerate `clk_wiz_0`). ROM:
  `python3 scripts/gen_fpga_rom.py --program eth10 --fsys 40e6 -o rtl2/stt_rom.vh`,
  `STT_NSM=1`.
- Wiring: JA1 (TD+) → 100 Ω → 100 nF → PC pin 3; JA2 (TD−) → 100 Ω → 100 nF
  → PC pin 6; GND to JA5 is optional here (the PC side is isolated).
- **Checks, in order:**
  1. The LED blinks at 0.5 Hz: frames are being handed to the chip.
  2. LA: D0 = JA1, D1 = JA2, capture 3 s.
     `bench_check.py eth t3.vcd tdp=D0 tdm=D1`. **Pass:** link pulses
     every 16 ms, a roughly 66 µs burst once a second, and TD+ and TD−
     never both high. This is checked before the cable goes on.
  3. The PC shows a link at **10 Mbit/s half duplex**.
  4. Wireshark on that interface: a 71-byte frame every second from
     `02:48:59:44:52:41`, type `0x88b5`, with the text *Hello from Hydra:
     10BASE-T from one 32-row state machine.*
  5. The NIC's CRC or receive-error counter does not climb (Windows:
     adapter statistics; Linux: `ethtool -S`).
  6. Change `MESSAGE` in `examples/eth10_tx.py`, regenerate the ROM,
     rebuild: the new text appears in Wireshark.
- **If there's no link:** swap JA1 and JA2; try 47 Ω; recheck the 40 MHz
  clock.

## T4. USB low speed at exactly 1.5 Mbit/s (1 hour, optional)

- Clock **48 MHz**. ROM:
  `python3 scripts/gen_fpga_rom.py --program usb_loopback --nsm 2 --fsys 48e6 --usb-period 32 -o rtl2/stt_rom.vh`,
  `STT_NSM=2`. Transmitter to receiver inside the FPGA, as before.
- LA: D0 = JA1 (D+), D1 = JA2 (D−). Capture 1 s.
  `bench_check.py usb t4.vcd dp=D0 dm=D1`.
- **Pass:** the shortest bit cell measures 666.7 ns ±1 sample (the earlier
  run was 4.17% fast), and the token decodes (PID 0x2D, field 0x03A) with
  its CRC5 ok. The LED shows received bytes, as on the earlier USB run.

## T5. The sniffer on a real UART (1 hour, optional)

- Clock 15.625 MHz. ROM:
  `python3 scripts/gen_fpga_rom.py --program example --example sniffer --nsm 5 -o rtl2/stt_rom.vh`,
  `STT_NSM=5`.
- Wiring: adapter TXD → **JB2** (line 1); tie **JB1** (line 0) to 3V3 with
  a jumper so it doesn't float; GND to JB5. Flags: JA1 uart230k, JA2
  uart460k, JA3 uart921k, JA4 i2c, JA5 spi. Flags latch until reset.
- For each baud in 230400, 460800, 921600, and then 115200: reset, then
  send a few lines of text (at least 8 characters) at that baud.
  LA: D0–D4 = JA1–JA5, D5 = JB2.
  `bench_check.py sniffer t5_<baud>.vcd uart230k=D0 uart460k=D1 uart921k=D2 i2c=D3 spi=D4 --expect uart460k`
  (use `--expect` with nothing after it for 115200).
- **Pass:** exactly the right flag rises for each baud, and none for
  115200 or for idle.
- The FPGA's 15.625 MHz can't run two of the simulated scenarios (UART 2%
  above 921600, SPI at 5 MHz); they pass at 45 MHz on the RTL.

## T6. A/B feeds and the latency probe (1–2 hours, optional)

**Feeds.** Clock 15.625 MHz. ROM:
`python3 scripts/gen_fpga_rom.py --program example --example ab_feeds --nsm 5 -o rtl2/stt_rom.vh`,
`STT_NSM=5`. At this clock the feeds run at 1.5625 Mbaud (10 clocks a bit),
and the wrapper holds GO high.
- LA: D0 = JA1 (A), D1 = JA2 (B). Capture 0.5 s.
  `bench_check.py feeds t6a.vcd a=D0 b=D1 --baud 1562500`.
- **Pass:** bytes 0x10–0x1B on both lines, and B after A by a constant
  **≈1984 ns** (31 clocks, ±1 sample).

**Probe.** ROM:
`python3 scripts/gen_fpga_rom.py --program example --example latency_probe --nsm 5 -o rtl2/stt_rom.vh`,
`STT_NSM=5`. `stt_responder` in the wrapper is the device under test. It
answers with the example's 22 latencies in order after each reset, then
stops answering.
- LA: D0 = JA1 (REQ), D1–D4 = JA2–JA5 (late flags for 20, 40, 80 and 160
  clocks), D5 = JB1 (echo), D6 = JB2 (ACK). Capture 20 ms: **start, then
  reset**.
  `bench_check.py probe t6b.vcd req=D0 late20=D1 late40=D2 late80=D3 late160=D4 ack=D6`.
- **Pass:** every request's flags match the latency it was given,
  including those one clock either side of each deadline, and the measured
  latencies agree with the list to within a sample.

---

## Results

| test | date | PASS/FAIL | measured | capture file |
|---|---|---|---|---|
| T0 UART bridge | | | | |
| T1 IRIG-B | | | PPS latency: | |
| T2 SPI (A–E) | | | UART printed: | |
| T3 Ethernet | | | link: / Wireshark: | |
| T4 USB 48 MHz | | | bit cell: | |
| T5 sniffer | | | flags per baud: | |
| T6 feeds / probe | | | skew: / flags: | |
