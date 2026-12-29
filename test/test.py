"""Tiny Tapeout test for tt_um_stt: load programs through the pins, run them,
and check what comes out of the pins.

This is the test the template's CI runs, twice: against the RTL in src/, and
against the gate-level netlist the GDS action produces (GATES=yes). So it
touches nothing but the Tiny Tapeout boundary -- no internal signal, no debug
port -- and everything it loads is built by the same encoder the rest of the
project uses (isa_bench/ and rtl2/tb/), not hand-copied bits.

The deep verification is elsewhere: cycle-exact lockstep of every machine
against the Python model, formal proofs, mutants, random programs
(`make rtl2-full`, `make formal`; see docs/validation.md). This file answers a
narrower question the template's flow is built to ask: does the chip that
comes out of hardening still load and run a program?

The program pair is SPEC 9.1's link with SPEC 8.4.1's fractional period, the
two newest features, both visible only at the pins:

  machine 0   the reference uart_rx, reading ui_in[0] at 16 clocks per bit
  machine 1   the reference uart_tx with link_in = 1, writing uo_out[0] at
              15.625 clocks per bit (P = 15, F = 160)

Nothing carries the bytes from one to the other except the link: no host port
is assigned. Bytes are driven in at one rate and must come out, in order, at
the other.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "isa_bench"))
sys.path.insert(0, os.path.join(ROOT, "rtl2", "tb"))

import cocotb                                            # noqa: E402
from cocotb.clock import Clock                           # noqa: E402
from cocotb.triggers import RisingEdge, Timer            # noqa: E402

from lockstep import CFG_BITS, config_word, encode_rows  # noqa: E402
from pinmap import PinPlan                               # noqa: E402
import programs as P                                     # noqa: E402

PERIOD_NS = 20            # the test is cycle-based; the chip is specified at 45 MHz (info.yaml)
NSM = 5
STT_ROWS = 32
RX_PIN = 0                # ui_in[0], machine 0 in0
TX_PIN = 0                # uo_out[0], machine 1 slot 0

P_IN, F_IN = 16, 0
P_OUT, F_OUT = 15, 160
DATA = [0x55, 0xC3, 0x00, 0xFF, 0x81, 0x7E, 0x47]


async def settle():
    await Timer(PERIOD_NS // 2, unit="ns")


def busy(dut):
    v = dut.uo_out.value
    return (int(v) & 1) if v.is_resolvable else 0


async def shift_ctl(dut, enable_bit, bits, nbits, tag, sets_run=False):
    """SPEC 10: one bit per clock on ui_in[4], enable on ui_in[enable_bit],
    never presenting a bit while uo_out[0] (imem busy) is high."""
    for i in range(nbits):
        stalled = 0
        while busy(dut):
            dut.ui_in.value = 0
            await RisingEdge(dut.clk)
            await settle()
            stalled += 1
            assert stalled < 300, f"{tag}: busy never cleared at bit {i}"
        dut.ui_in.value = (1 << enable_bit) | (((bits >> i) & 1) << 4)
        await RisingEdge(dut.clk)
        await settle()
    dut.ui_in.value = 0
    await RisingEdge(dut.clk)
    await settle()
    # The last row is still being written back. Changing the machine select
    # (uio_in[7:5]) before busy clears corrupts the next load: the first
    # config bit of the next machine was lost exactly this way.
    # Not after the pin assignment: its last bit sets `run`, and from then on
    # uo_out[0] is a protocol pin, not busy.
    stalled = 0
    while not sets_run and busy(dut):
        await RisingEdge(dut.clk)
        await settle()
        stalled += 1
        assert stalled < 300, f"{tag}: busy never cleared after the last bit"


def uart_levels(data, bit, t0, gap_bits=2):
    """Line level per clock for 8N1 frames with bit boundaries at
    t0 + k * bit (bit may be fractional), so the driver is a real-rate UART
    and not one quantized to the chip's clock."""
    edges = []                       # (start cycle, level)
    k = 0.0
    for b in data:
        for lvl in [0] + [(b >> i) & 1 for i in range(8)] + [1]:
            edges.append((t0 + k * bit, lvl))
            k += 1
        k += gap_bits
    end = t0 + k * bit

    def level(t):
        lvl = 1
        for s, v in edges:
            if s <= t:
                lvl = v
            else:
                break
        return lvl
    return level, end


def uart_decode(samples, bit):
    """8N1 frames from one sample per clock: find a falling edge from idle,
    sample each bit at its middle."""
    out, t = [], 1
    while t < len(samples):
        if samples[t - 1] == 1 and samples[t] == 0:
            mid = [int(round(t + (k + 0.5) * bit)) for k in range(10)]
            if mid[-1] >= len(samples):
                break
            bits = [samples[m] for m in mid]
            ok = bits[0] == 0 and bits[9] == 1
            out.append((sum(b << i for i, b in enumerate(bits[1:9])), ok))
            t = mid[-1]
        t += 1
    return out


@cocotb.test()
async def link_bridge_through_pins(dut):
    rx, _ = P.stt_uart_rx(P_IN)
    tx, _ = P.stt_uart_tx(P_OUT)
    rx.F, tx.F = F_IN, F_OUT
    cores = [rx, tx]
    words = []
    for core in cores:
        w, decoded = encode_rows(core.p)
        core.p = decoded
        words.append(w)

    plan = PinPlan(nsm=NSM)
    plan.read(0, 0, RX_PIN)
    plan.read(0, 1, RX_PIN)
    plan.drive(1, 0, TX_PIN)
    link_in = [0, 1] + [0] * (NSM - 2)
    sel, nsel = plan.chain([rx.p, tx.p] + [None] * (NSM - 2), link_in)

    cocotb.start_soon(Clock(dut.clk, PERIOD_NS, unit="ns").start())
    dut.ena.value = 1
    dut.ui_in.value = 0
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    for _ in range(5):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await settle()

    for k, core in enumerate(cores):
        # Machine select, SPEC 10. Change it at the falling edge and let a whole
        # clock pass: a bare half-period wait from the falling edge lands ON the
        # next rising edge, and the first config bit then races the select.
        dut.uio_in.value = k << 5
        await RisingEdge(dut.clk)
        await settle()
        await shift_ctl(dut, 1, config_word(core, link_in=link_in[k]),
                        CFG_BITS, f"config m{k}")
        padded = list(words[k]) + [0] * (STT_ROWS - len(words[k]))
        bits = 0
        for i, w in enumerate(padded):
            bits |= w << (32 * i)
        await shift_ctl(dut, 0, bits, 32 * STT_ROWS, f"imem m{k}")
    dut.uio_in.value = 0
    await shift_ctl(dut, 2, sel, nsel, "pin assignment", sets_run=True)
    dut._log.info(f"loaded 2 machines; pin chain {nsel} bits; link 0 -> 1")

    # RX idles high. Give the machines a moment after `run` before traffic.
    dut.ui_in.value = 1 << RX_PIN
    for _ in range(40):
        await RisingEdge(dut.clk)
    await settle()

    level, end = uart_levels(DATA, P_IN + F_IN / 256, t0=10)
    bit_out = P_OUT + F_OUT / 256
    total = int(end + 14 * bit_out * 2)
    samples = []
    for t in range(total):
        dut.ui_in.value = level(t) << RX_PIN
        await RisingEdge(dut.clk)
        await settle()
        samples.append((int(dut.uo_out.value) >> TX_PIN) & 1)

    frames = uart_decode(samples, bit_out)
    got = [b for b, ok in frames if ok]
    dut._log.info(f"sent {[hex(b) for b in DATA]}")
    dut._log.info(f"got  {[hex(b) for b in got]}  ({len(frames)} frames)")
    assert all(ok for _, ok in frames), "a frame had a bad start or stop bit"
    assert got == DATA, "bytes through the link differ from bytes sent"
