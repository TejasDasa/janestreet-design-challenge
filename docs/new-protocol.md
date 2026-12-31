# Trying a new protocol without touching the RTL

The chip's protocols are programs. This page takes one from an empty file to
bytes on the pins of the RTL, using nothing but the tools in this repository.
Nothing below edits a line of Verilog.

## What runs where

| on the chip | on the host |
|---|---|
| All protocol timing: every edge, every sample, start/stop detection, bit counting, CRC, bit stuffing, NRZI. One 32-bit row per clock, no stalls (SPEC §8.1), so timing is exact and is read off the program. | Loading: three serial chains per machine -- configuration, 32 program rows, then the pin assignment, which sets `run` (SPEC §10). |
| Moving bytes between machines (links, SPEC §9.1). | Supplying and collecting *bytes*, not bits, through a 16-clock serial port (SPEC §11.2), when the protocol needs data from outside. |

The host never touches a protocol bit. A WS2812 LED string, for example,
needs a pulse width right to ±150 ns; the host only hands over colour bytes,
at whatever pace it likes, through a 4-deep FIFO.

## The loop

```bash
python3 scripts/stt_build.py examples/ws2812.py           # encode, check pins, run the model
python3 scripts/stt_build.py examples/ws2812.py --rtl     # ... and load it into the RTL and run it there
python3 scripts/stt_build.py examples/ws2812.py --emit build/ws2812   # the load image for a real host
make examples          # every example, model only (part of make check)
make examples-rtl      # every example, model and RTL
```

`--rtl` needs cocotb and Icarus (`test/requirements.txt`). Everything else is
plain Python 3.

Each run prints the same verdict for the model and the RTL, from the
example's own `check()`:

```
== ws2812 at 50 MHz
  machine 0: 10 rows of 32, config 109 bits
  pin assignment: 114 bits; host port: stb ui_in[7], din ui_in[6], dout uo_out[7]
  model (6000 cycles): PASS  latched ['0x0', '0xff', '0x0', '0x81', '0x18', '0xa5'] ...
  RTL   (6000 cycles after load): PASS  latched ['0x0', '0xff', '0x0', '0x81', '0x18', '0xa5'] ...
```

## Anatomy of a protocol file

[`examples/ws2812.py`](../examples/ws2812.py) is the one to copy. It has four
parts.

**1. The program: rows.** A row is *when this test passes, do these
actions and pin operations, then go to `t`; otherwise go to `f`*. `f`
defaults to the row itself, so a row with no `f` is a wait.

```python
Row("H1",  "tmr",   "CHK", act=["cdec"]),        # wait for the timer tick, count the bit
Row("CHK", "srbit", "H2",  f="Z0"),              # top bit of the shift register: 1 -> H2, 0 -> Z0
Row("Z0",  "always","W0",  pins={0: "lo"}),      # drive slot 0 low, go on
```

| part | choices | SPEC |
|---|---|---|
| test | `always`, `tmr` (timer tick), `fifo` (TX FIFO has a byte), `cz`/`c2z` (counter zero), `srbit`, `in0h`/`in0l`/`in1h`/`in1l` (input pins, through a 2-cycle synchronizer), `stall` | §4 |
| actions | `load`/`loadk` (byte from the FIFO / a constant), `shift`, `push` (to the host, or down a link), `cload`/`cdec`, `trst`/`thalf` (restart the timer), CRC and bit-stuffer steps, `call`/`ret` | §6 |
| pin ops | per slot: `hi`, `lo`, `sr` (the bit being shifted out), `tgl`; a slot pair for differential lines | §7 |

Not every combination of actions fits in one row; the encoder refuses those
and §6.1 says why. At most 32 rows.

**2. The machine: `SttCore`.** The program plus its configuration: the timer
period `period` (and `period_frac` for a fractional one, §8.4.1), shift
direction and width, counter reload values, constant byte, and its output
slots (`"pp"` push-pull or `"od"` open drain).

**3. `build(clock_hz)`: machines and pins.** Which machine drives which pin
and reads which pin. Pins 0-7 are `uo_out` for outputs and `ui_in` for
inputs; 8-15 are `uio`, which can be either -- and the only place an open
drain slot can actually release a line (§11.1). A machine with `link_in: 1`
takes its TX bytes from the previous machine's `push` instead of the host.
Optional: `host_bytes` to feed TX FIFOs, `host_read` to drain RX FIFOs,
`stimulus(t)` to drive input pins, `device(t, uo_out)` for a far end that
reacts to the chip's outputs (it sees `uo_out` as it stood after the
previous clock), and `watch` for the pins to record. A module-level
`SCENARIOS` list runs the same image against several worlds: `build()` and
`check()` read the current one from the `STT_SCENARIO` environment variable,
and the programs must not change between scenarios.

**4. `check(trace)`: what correct means.** It gets one level per clock for
each watched pin and returns pass or fail. The same function judges the
model and the RTL. Write it as the device on the other end would see the
wire, not as a copy of the program -- `ws2812.py` decodes pulse widths the way
the LED does and checks each against the datasheet window.

## What happens on `--rtl`

1. `scripts/stt_build.py` encodes the rows with the frozen encoder
   (`rtl2/tb/lockstep.encode_rows`), packs the configuration
   (`lockstep.config_word`) and the pin assignment (`isa_bench/pinmap.py`,
   which rejects plans that cannot work, such as open drain on `uo_out`).
2. `test/test_load.py` boots `tt_um_stt` from `src/` -- the same files Tiny
   Tapeout hardens -- and loads it **through the pins only**, using
   `host/stt_host.py`.
3. It runs the clock, drives the stimulus, writes host bytes through the
   §11.2 port, records the watched pins, and hands the trace to `check()`.

`host/stt_host.py` is the host code a board would run: plain generators with
no imports, so the same file works under MicroPython. One `yield` is one
clock: the board applies the pins, clocks once, and sends back `uo_out`.

## Running it on the demo board

The chip cannot load itself. It has no USB and no flash, and its program
lives in flip-flops that are cleared at power-off. Something has to shift the
image in through the pins after every power-up. On the Tiny Tapeout demo
board, that is the board's RP2040/RP2350, running Tiny Tapeout's MicroPython
firmware. `host/tt_board.py` is the layer between `stt_host.py` and that
firmware.

```
python3 scripts/stt_build.py examples/ws2812.py --clock-hz 45e6 --emit out/
mpremote cp out/image.json out/stt_host.py out/tt_board.py :
```

then at the board's REPL:

```python
import tt_board
b = tt_board.Board()          # selects tt_um_stt; the RP drives ui_in and the clock
b.load_file("image.json")     # reset, load every machine, set run (~1,300 clocks per machine)
b.write_bytes()               # optional: the image's host bytes, hand-clocked
b.run()                       # PWM clock at the image's clock_hz: real protocol timing
```

There is also `b.step_run(n, stimulus, watch)`. It clocks n times by hand,
plays the host and records the pins you watch. Timing in clocks is exact. In
wall time it is much slower: each hand clock is several MicroPython calls
(estimated at tens of microseconds, not measured). Use it to debug on silicon.

**What this has and has not been tested against.** `stt_build.py --board`
runs `tt_board.py`, unmodified, against the chip RTL through
`test/test_board.py`. There, a stand-in for the firmware's `tt` object turns
each `clock_project_once()` into one real clock. It also models the shared
`uio` pins and fails on any clock where the RP and the chip both drive one.
Both examples pass that way (`make examples-rtl`). The stand-in is written from
the firmware's source; real MicroPython and a real board have not run it,
because no chip exists yet.

**The limit.** The host byte port moves one bit per chip clock, so host bytes
can only be exchanged while the RP clocks by hand. A program that consumes
host bytes, such as `ws2812.py`, therefore emits them at hand-clock speed.
Full-speed streaming needs a PIO program on the RP2040 that generates the
clock and the strobe together, and that is not written. Programs whose data
comes from pins rather than from the host, such as `uart_bridge.py`, run at
full speed under `run()`.

## The examples

| file | what it shows |
|---|---|
| [`ws2812.py`](../examples/ws2812.py) | A protocol nothing in the design anticipates: pulse-width encoded LED data, 10 rows, host-fed. Every pulse inside the WS2812B window at 50 MHz. |
| [`uart_bridge.py`](../examples/uart_bridge.py) | Two unmodified reference programs joined by a link: UART in at 1 Mbaud, out at 3 Mbaud with a fractional period. No host in the data path. |
| [`sniffer.py`](../examples/sniffer.py) | Five detectors on the same two wires: UART at three bauds, I²C and SPI, each raising its own flag pin. Uses `SCENARIOS`: one image, twelve worlds (each protocol, ±2% baud, I²C built to look like SPI, idle, noise), each with the flags it must raise. |
| [`ab_feeds.py`](../examples/ab_feeds.py) | Exchange-style A/B feeds: bursts of UART frames on two lines, the same bytes, B trailing A by an exact, constant number of clocks. A link carries the bytes from A to B. |
| [`usb_ls.py`](../examples/usb_ls.py) | USB low speed: the reference token transmitter (SYNC, PID, field, CRC5, stuffing, NRZI, SE0) on one machine and the reference receiver on another, joined through uio pads on the chip. One packet per scenario; `check()` decodes the wire as a USB receiver and compares what machine 1 received. |
| [`irig_b.py`](../examples/irig_b.py) | IRIG-B time-code receiver: classifies 2/5/8 ms pulses, locks onto the frame, raises PPS a fixed 2 clocks after every second's start edge, and hands the host the symbols. Reads its own LOCK pin back through a uio pad to know its state. Simulated at 500 kHz (an IRIG-B second is 45 million clocks at 45 MHz); only the timer period changes with the clock. FPGA bench: [`irig-bench.md`](irig-bench.md). |
| [`eth10_tx.py`](../examples/eth10_tx.py) | 10BASE-T Ethernet transmit from two pins: Manchester at 10 Mbit/s on the D+/D- pair slot, link pulses every 16 ms, host-supplied frames with CRC-32. Needs a 40 MHz clock (4 clocks a bit). FPGA bench procedure: [`eth10-bench.md`](eth10-bench.md). |
| [`latency_probe.py`](../examples/latency_probe.py) | Times a device's responses. Uses `device`: a simulated device under test that reacts to the chip's outputs. Four deadline monitors sort each response into five latency bins, switching exactly at the deadline. |

The reference programs in `isa_bench/programs.py` -- UART, SPI, I2C master
and target, JTAG, USB low speed -- are written the same way and are the
larger examples.

## When it does not work

- The encoder refuses the row: an action combination that does not fit
  (§6.1). Split it across two rows.
- `PinPlan` refuses the assignment: the message names the rule.
- Model passes, RTL fails: that is a bug in the chip or in the model, and
  exactly what this tool is for -- the first run of `ws2812.py` on the RTL
  found one in the host port (SPEC §11.2, *History*).
- Both fail: the program. The model runs in milliseconds and
  `simulate_model()` returns every pin's history; start there.
