<!---
This file is used to generate the Tiny Tapeout datasheet. The full design
documentation is docs/SPEC.md (architecture and instruction set) and
docs/writeup.md (the story of the design and its verification).
-->

## How it works

Hydra is a programmable protocol emulator. Five independent state machines bit-bang hardware protocols from firmware.
Each runs a program of up to 32 rows, executes exactly one 32-bit row per
clock -- no pipeline, no stalls -- and owns a shift register, three counters,
a CRC unit, a timer with a fractional period, and 4-deep TX and RX FIFOs.
Which protocols the chip speaks is decided by the program loaded, not by the
silicon: UART, SPI, I2C, JTAG and USB low speed all run on the same RTL.

Every machine output (3 slots per machine) can drive any of the 16 output
pins, and every machine input can read any of the 16 input pins; the
assignment is loaded with the programs. A machine's `push` can be routed into
the next machine's TX FIFO (a link), so protocols can be chained -- for
example a UART receiver feeding a UART transmitter at a different baud rate.

The full architecture and instruction set are in `docs/SPEC.md`.

## How to test

Loading uses `ui_in` and `uio_in[7:5]` while the chip is not running
(SPEC section 10):

1. Hold `rst_n` low, then release it.
2. For each machine k: put k on `uio_in[7:5]`, then shift its 109-bit
   configuration on `ui_in[4]` with `ui_in[1]` high, LSB first, one bit per
   clock. Then shift its 32 x 32-bit program the same way with `ui_in[0]`
   high. Never present a bit while `uo_out[0]` (busy) is high.
3. Shift the pin assignment with `ui_in[2]` high. Its last bit sets `run`;
   from then on every pin belongs to the loaded programs.

The bit streams are generated from Python by the same encoder the tests use
(`isa_bench/`, `rtl2/tb/lockstep.py`); `test/test.py` is a complete worked
example that loads a UART receiver and a linked UART transmitter and checks
the bytes on the pins.

## External hardware

Whatever the loaded protocol talks to: a USB-serial adapter for UART, a SPI
flash, an I2C device, a JTAG target. A host (the demo board's
microcontroller) loads the programs.
