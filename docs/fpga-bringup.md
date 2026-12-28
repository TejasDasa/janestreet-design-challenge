# FPGA bring-up wiring

FPGA bring-up only. None of this is part of the ASIC submission; it exists so
the design can be exercised on real pads before tape-out.

Board: Cora Z7-07S. `tt_um_stt` runs from a PL-side loader (`rtl2/stt_loader.v`)
with no host involvement — reset to running program. The system clock is the
Clocking Wizard `clk_out1` at **15.625 MHz**.

Regenerate the ROM for a stage with `scripts/gen_fpga_rom.py --program <name>`;
the generator prints the pin plan it encoded, and that printout is the
authority, not this table. Regenerating never requires editing RTL.

## UART bridge over a link (SPEC §9.1, §8.4.1)

**Status: passes in simulation, not yet run on the bench.**

Two machines, and nothing relays between them except the link. Machine 0
runs the reference `uart_rx`, machine 1 the reference `uart_tx` with
`link_in` = 1, so every byte machine 0 `push`es lands in machine 1's TX FIFO
(SPEC §9.1). No host port is assigned; `stt_hostread.v` sits idle. Both
timers use the fractional period (SPEC §8.4.1): at 15.625 MHz, 115200 baud is
135.63 clocks, which is P = 135, F = 162 (+0.0006%), against +0.27% from the
best integer.

With one USB-serial adapter this is an **echo**: type into a terminal, and
each character comes back through RX → link → TX.

Generate with (this is what the tracked `rtl2/stt_rom.vh` holds):

```
python3 scripts/gen_fpga_rom.py --program uart_bridge --nsm 2 -o rtl2/stt_rom.vh
```

`--baud` sets the receive side (default 115200), `--baud-out` the transmit
side (default: the same). `--no-frac` builds integer periods for comparison.
`STT_NSM = 2`; `LOOPBACK_INTERNAL` does not matter (the ROM gates it off).
No new source files: `scripts/fpga_sources.tcl` is unchanged.

### Wiring

| Cora Z7 | signal | direction | adapter |
|---|---|---|---|
| JA2 | TX (`uo_out[1]`) | FPGA → adapter | RXD |
| JB1 | RX (`uio[0]`) | adapter → FPGA | TXD |
| JA5 | GND | — | GND |

TX is on JA2, not JA1, on purpose: while the loader runs, `uo_out[0]` carries
`imem_ld_busy` (`stt_chip.v`), which an adapter would print as garbage on
every reset. The chip releases JB1 (an open-drain slot holding 1). With
nothing plugged in, JB1 floats and the receiver may decode noise into bytes;
the batch build below adds a weak `PULLUP` on `uio[0]`. If you build from the
GUI project, add `set_property PULLUP true [get_ports {uio[0]}]` to the XDC,
or just keep the adapter connected.

Terminal: 115200 8N1, no flow control, local echo **off** (the board is the
echo).

### What to expect

- Every character typed comes back once.
- The green LED lights for ~134 ms after any traffic on TX
  (`stt_fpga_top.v`, bridge ROM only). Dark while typing means nothing is
  coming out.
- Pasting a long block should come back intact. At equal rates the
  transmitter keeps up with back-to-back input; the Python model ran 600
  back-to-back bytes with no loss.
- With `--baud-out` slower than `--baud`, bursts longer than about five bytes
  lose data. That is SPEC §9.1's rate rule, not a fault: the link is 4 deep and
  has no back-pressure. Machine 0's `rx_ovf` records it, but nothing on the
  FPGA brings that flag out to a pin.

### What the simulation shows

`make fpga-bridge-sim` (`rtl2/tb/tb_fpga_bridge.v`) plays the PC side in real
time: it drives JB1 with bit boundaries at exact multiples of 1e9/baud ns and
decodes JA2 the same way. It sends 18 bytes back to back (`"Link 0->1
ok\r\n"`, `00 FF 55 C3`). It checks they all come back, that the link never
dropped one, and that every TX edge sits on the ideal grid:

| case | P, F | bytes | worst edge error |
|---|---|---|---|
| 115200 | 135, 162 | 18/18 | 1.53 clocks, 1.1% of a bit, at bit 4 |
| 1 Mbaud | 15, 160 | 18/18 | 1.50 clocks, 9.6% of a bit, at bit 4 |
| 1 Mbaud `--no-frac` | 16, 0 | 18/18 | **3.38 clocks, 21.6% of a bit, at bit 9** |

With the fractional period, the error stays bounded and doesn't grow along the
frame. With an integer period, it accumulates toward the stop bit. A mid-bit
sampler still decodes 2.4% per bit, so the integer case still gets its bytes
through at 1 Mbaud. The testbench requires that integer case to exceed the
2-clock limit, so the comparison is a checked result.
A 921600 → 115200 ROM makes the testbench fail as it should (6 of 18 bytes,
`rx_ovf` set).

As with every row here, the bytes and rates are checked against the
testbench's own model of a UART, written here. Only the bench can show that a
real adapter agrees.

## SPI flash: JEDEC ID

**Status: passes in simulation, has not yet worked on the bench.** One attempt
against a real W25Q128JV did not work, and the cause is undiagnosed.

Two machines. Machine 0 drives the SPI bus (the reference program from
`isa_bench/`, unmodified — only the pin plan differs). Machine 1 prints what
came back over UART at 9600 baud. `stt_hostread.v` relays bytes from machine
0's RX FIFO into machine 1's TX FIFO.

Generate with:

```
python3 scripts/gen_fpga_rom.py --program spi_flash --nsm 2 --div 8 -o rtl2/stt_rom.vh
```

`--sck-div` sets the SCK divisor (default 64). Set `LOOPBACK_INTERNAL = 0`;
the ROM also gates it, so a non-loopback ROM cannot close the internal path.

### Wiring

Device under test: W25Q128JV serial flash, 8-pin SOIC-208. Pin numbers below
are from the datasheet §3.3 *Pin Description SOIC 208-mil*, not from memory.

| Cora Z7 | signal | direction | flash pin | flash name |
|---|---|---|---|---|
| JA1 | MOSI | FPGA → flash | 5 | DI (IO0) |
| JA2 | SCK | FPGA → flash | 6 | CLK |
| JA3 | /CS | FPGA → flash | 1 | /CS |
| JB1 | MISO | flash → FPGA | 2 | DO (IO1) |
| JA5 | GND | — | 4 | GND |
| JA6 | 3V3 | — | 8 | VCC |

JA4 is UART TX and does **not** go to the flash — it goes to the RX pin of a
USB-serial adapter, with that adapter's ground tied to board ground. 9600 8N1.

Two flash pins must be tied high and are not in the table because they are not
FPGA signals: **pin 3 (/WP)** and **pin 7 (/HOLD or /RESET)**, both to 3V3.
Most breakout boards already pull these up — check the board before adding
jumpers, and check that the breakout is a 3.3 V part.

Pmod pin numbering is the Digilent 12-pin standard: top row 1–4 signal,
5 GND, 6 VCC; bottom row 7–10 signal, 11 GND, 12 VCC.

MISO arrives on a `uio` pin whose output enable the program releases, so the
flash can drive it. `rtl2/tb/tb_fpga_spi.v` asserts that release before the
first transaction — if the chip drove that pin it would fight the flash.

### What to expect

The 9Fh Read JEDEC ID instruction returns, MSB first, the Winbond
manufacturer ID then two device ID bytes (memory type, then capacity).
From the datasheet §8.1.1 *Manufacturer and Device Identification*:
manufacturer **EFh**, and for instruction 9Fh the W25Q128JV device ID is
**7018h**. So the three bytes are **EF 70 18**.

The UART prints **four** bytes, not three: `FF EF 70 18`. The bus is full
duplex, so the first byte captured is whatever MISO held while `9F` was
going out — with the line released and pulled up, that is `FF`. It is not
part of the JEDEC ID.

SCK is **244.1 kHz** at the default divisor of 64 (15.625 MHz / 64), far
below anything the part cares about. The transaction is **SPI mode 0**:
CPOL = 0 because SCK idles low, CPHA = 0 because the program shifts in the
rise row. The datasheet states *"SPI bus operation Mode 0 (0,0) and 3 (1,1)
are supported"*, so the program and the part agree and nothing needed changing.

### What a passing run does and does not show

`rtl2/tb/tb_fpga_spi.v` runs this against `rtl2/tb/spi_flash_model.v`, which
**we wrote**. Passing in simulation validates the plumbing — pin plan, CS
idling high, MISO released, bit order, the relay, the UART sequence — and
says nothing about a real W25Q128JV. The expected bytes come from the
datasheet and are programmed into our own model, so the simulation cannot
disconfirm them. Only a run against the real part can.
