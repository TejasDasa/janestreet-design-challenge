"""Directed test for stt_hostbuf: depth, overflow, underflow, sticky flags.

The chip-level test never fills a FIFO -- that is the point of depth 4, which
gives a byte every 30 cycles at the fastest receiver against a host servicing
every 5. So the boundary behaviour SPEC section 9 specifies has no coverage
there at all, and a sticky flag nothing ever sets is a gate that cannot fail.

This drives stt_hostbuf directly and checks:

  * exactly DEPTH bytes fit, and host_tx_full rises on the last one;
  * a write to a full FIFO is DROPPED and leaves the contents intact and in
    order -- not overwriting the oldest, which would corrupt a byte stream;
  * a pop from an empty FIFO is a no-op;
  * both set a sticky flag that stays set;
  * the flags are PER MACHINE: overflowing machine 0 does not flag machine 1.

A second test, `links`, covers SPEC 9.1 at this level, where a push and a
host write can be placed on exactly the cycles that matter:

  * with link_in[1] set, machine 0's push lands in machine 1's TX FIFO and
    not in machine 0's RX FIFO;
  * a host write to the linked machine 1 is ignored;
  * a link push onto a full FIFO is dropped, sets machine 0's rx_ovf (the
    UPSTREAM machine) and nobody else's, and a pop on the same cycle does not
    make room;
  * the ring wraps: link_in[0] makes machine NSM-1 feed machine 0.

That per-machine point matters because per-machine FIFOs are the reason this module is
not shared, so cross-talk between them would defeat the point.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

from steps import PERIOD_NS, i_, settle

NSM = 5
DEPTH = 4


async def host_write(dut, k, byte):
    dut.host_sel.value = k
    dut.host_tx_data.value = byte
    dut.host_tx_we.value = 1
    await RisingEdge(dut.clk)
    await settle(dut)
    dut.host_tx_we.value = 0
    await settle(dut)


async def machine_pop(dut, k):
    dut.tx_pop.value = 1 << k
    await RisingEdge(dut.clk)
    await settle(dut)
    dut.tx_pop.value = 0
    await settle(dut)


async def machine_push(dut, k, byte):
    dut.rx_data.value = byte << (k * 8)
    dut.rx_push.value = 1 << k
    await RisingEdge(dut.clk)
    await settle(dut)
    dut.rx_push.value = 0
    await settle(dut)


async def host_read(dut, k):
    dut.host_sel.value = k
    await settle(dut)
    v = i_(dut.host_rx_data, "host_rx_data")
    dut.host_rx_re.value = 1
    await RisingEdge(dut.clk)
    await settle(dut)
    dut.host_rx_re.value = 0
    await settle(dut)
    return v


async def reset(dut):
    dut.host_sel.value = 0
    dut.host_tx_we.value = 0
    dut.host_tx_data.value = 0
    dut.host_rx_re.value = 0
    dut.tx_pop.value = 0
    dut.rx_push.value = 0
    dut.rx_data.value = 0
    dut.link_in.value = 0
    dut.rst_n.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await settle(dut)


@cocotb.test()
async def fifo_boundaries(dut):
    cocotb.start_soon(Clock(dut.clk, PERIOD_NS, unit="ns").start())
    await reset(dut)

    assert i_(dut.tx_ne, "tx_ne") == 0, "TX should be empty out of reset"
    assert i_(dut.rx_ovf, "rx_ovf") == 0 and i_(dut.tx_unf, "tx_unf") == 0, \
        "sticky flags should be clear out of reset"

    # ---- TX: fills to DEPTH, then drops -----------------------------------
    for i in range(DEPTH):
        dut.host_sel.value = 0
        await settle(dut)
        assert not i_(dut.host_tx_full, "host_tx_full"), (
            f"TX reported full after only {i} of {DEPTH} bytes")
        await host_write(dut, 0, 0xA0 + i)
    dut.host_sel.value = 0
    await settle(dut)
    assert i_(dut.host_tx_full, "host_tx_full"), (
        f"TX should be full after {DEPTH} bytes")

    await host_write(dut, 0, 0xEE)          # dropped
    assert i_(dut.tx_unf, "tx_unf") == 0, "a TX overflow must not flag underflow"

    # the four originals survive, in order, and 0xEE is nowhere
    for i in range(DEPTH):
        got = i_(dut.tx_data, "tx_data") & 0xFF
        assert got == 0xA0 + i, (
            f"TX byte {i} is 0x{got:02x}, expected 0x{0xA0 + i:02x} -- a full "
            f"FIFO must drop the NEW byte, not overwrite the oldest")
        await machine_pop(dut, 0)
    assert i_(dut.tx_ne, "tx_ne") == 0, "TX should be empty after DEPTH pops"

    # ---- TX underflow ------------------------------------------------------
    await machine_pop(dut, 0)
    assert i_(dut.tx_unf, "tx_unf") & 1, "a pop from empty must set tx_unf"
    unf_after = i_(dut.tx_unf, "tx_unf")
    await machine_pop(dut, 0)
    assert i_(dut.tx_unf, "tx_unf") == unf_after, "tx_unf must be sticky"

    # ---- RX overflow, on a DIFFERENT machine ------------------------------
    for i in range(DEPTH):
        await machine_push(dut, 2, 0xB0 + i)
    assert i_(dut.rx_ovf, "rx_ovf") == 0, f"no overflow at {DEPTH} pushes"
    await machine_push(dut, 2, 0xFF)        # dropped
    assert i_(dut.rx_ovf, "rx_ovf") & (1 << 2), "a push onto full must set rx_ovf"

    for i in range(DEPTH):
        got = await host_read(dut, 2)
        assert got == 0xB0 + i, (
            f"RX byte {i} is 0x{got:02x}, expected 0x{0xB0 + i:02x}")
    dut.host_sel.value = 2
    await settle(dut)
    assert not i_(dut.host_rx_ne, "host_rx_ne"), "RX should be empty after DEPTH reads"

    # ---- the flags are PER MACHINE ----------------------------------------
    ovf, unf = i_(dut.rx_ovf, "rx_ovf"), i_(dut.tx_unf, "tx_unf")
    assert ovf == (1 << 2), (
        f"rx_ovf is 0x{ovf:02x}; only machine 2 overflowed, so the FIFOs are "
        f"not independent")
    assert unf == (1 << 0), (
        f"tx_unf is 0x{unf:02x}; only machine 0 underflowed")

    # ---- reset clears them -------------------------------------------------
    await reset(dut)
    assert i_(dut.rx_ovf, "rx_ovf") == 0 and i_(dut.tx_unf, "tx_unf") == 0, \
        "reset must clear the sticky flags"

    dut._log.info(
        f"hostbuf: depth {DEPTH} exact, full drops the new byte and keeps order, "
        f"empty pop is a no-op, both flags sticky and per machine, reset clears")


@cocotb.test()
async def links(dut):
    cocotb.start_soon(Clock(dut.clk, PERIOD_NS, unit="ns").start())
    await reset(dut)
    dut.link_in.value = 1 << 1

    # machine 0's push goes to machine 1's TX FIFO, visible the next cycle
    await machine_push(dut, 0, 0x5A)
    assert (i_(dut.tx_ne, "tx_ne") >> 1) & 1, "link push did not reach m1 TX"
    assert i_(dut.tx_data, "tx_data") >> 8 & 0xFF == 0x5A, "wrong byte on link"
    dut.host_sel.value = 0
    await settle(dut)
    assert not i_(dut.host_rx_ne, "host_rx_ne"), \
        "a linked push must not also reach the upstream RX FIFO"

    # host writes to the linked machine are ignored
    await host_write(dut, 1, 0xEE)
    await machine_pop(dut, 1)
    assert not (i_(dut.tx_ne, "tx_ne") >> 1) & 1, \
        "host write reached a linked TX FIFO"

    # fill the link, then push and pop on the same cycle: dropped
    for i in range(DEPTH):
        await machine_push(dut, 0, 0xC0 + i)
    assert i_(dut.rx_ovf, "rx_ovf") == 0, "no loss yet at DEPTH pushes"
    dut.rx_data.value = 0xFF
    dut.rx_push.value = 1
    dut.tx_pop.value = 1 << 1
    await RisingEdge(dut.clk)
    await settle(dut)
    dut.rx_push.value = 0
    dut.tx_pop.value = 0
    await settle(dut)
    assert i_(dut.rx_ovf, "rx_ovf") == 1, (
        f"rx_ovf is {i_(dut.rx_ovf, 'rx_ovf'):#x}: a push onto a link that was "
        f"full at the start of the cycle must be dropped and flag machine 0 only")
    rest = []
    while (i_(dut.tx_ne, "tx_ne") >> 1) & 1:
        rest.append(i_(dut.tx_data, "tx_data") >> 8 & 0xFF)
        await machine_pop(dut, 1)
    assert rest == [0xC1, 0xC2, 0xC3], f"link contents after the drop: {rest}"

    # the ring wraps: machine NSM-1 feeds machine 0
    await reset(dut)
    dut.link_in.value = 1
    await machine_push(dut, NSM - 1, 0x77)
    assert i_(dut.tx_ne, "tx_ne") & 1 and i_(dut.tx_data, "tx_data") & 0xFF == 0x77, \
        "machine NSM-1 does not feed machine 0"
    dut._log.info("links: push routed, host ignored, start-of-cycle full, "
                  "upstream rx_ovf, ring wraps")
