"""SPEC 9.1 links and SPEC 8.4.1 fractional period, through the chip boundary.

Machine 0 runs the unmodified `uart_rx`; machine 1 runs the unmodified
`uart_tx` with `link_in` set and a fractional period. Machine 0's pushes go
into machine 1's TX FIFO and come out on a pin at a different baud. Nothing
else carries the bytes: the host never writes machine 1.

The model side is isa_bench/link.py, which is authoritative (SPEC 0). It is
stepped cycle by cycle beside the RTL, and on every cycle the test compares
both machines' whole architectural state (including the timer's phase
accumulator, tacc), tx_pop and rx_push per machine, machine 1's output pin,
and machine 0's sticky rx_ovf.

The host port is exercised against the link too (SPEC 11.2):

  * every frame selects machine 1 with wr = 1 and a byte of 0xEE. A linked
    TX FIFO must ignore the host, so if one of those bytes got in, machine 1
    would load it and diverge from the model at once;
  * the status nibble machine 0 reports must show rx_ne = 0 throughout,
    since its pushes no longer reach its RX FIFO.

LINK_CASE selects the traffic:
  bridge    in at P=32, out at P=12 F=171: the consumer keeps up, no loss
  overflow  in at P=12, out at P=120: the consumer is too slow, the link
            drops bytes, and rx_ovf on machine 0 must rise on exactly the cycle
            the model says
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

from lockstep import CFG_BITS, config_word, encode_rows
from pinmap import PinPlan
from steps import PERIOD_NS, Divergence, i_, settle
from test_chip import (shift_ctl, slice_of, STT_ROWS, NSM, NSLOT,
                       HOST_STB_PIN, HOST_DIN_PIN, HOST_DOUT_PIN, FRAME)

import programs as P
from devices import UartDriver, UartMonitor
from link import Link
from world import World

ADDR_W, SR_W, CNT_W, TIMER_W = 5, 8, 8, 16
FIELDS = ("row", "link", "sr", "cnt", "c2", "crc", "tcount", "pinv", "tacc")
WIDTHS = dict(row=ADDR_W, link=ADDR_W, sr=SR_W, cnt=CNT_W, c2=CNT_W, crc=5,
              tcount=TIMER_W, pinv=NSLOT, tacc=8)
RX_PIN, TX_PIN = 0, 0          # ui_in[0] into machine 0; uo_out[0] from machine 1

CASES = {
    "bridge":   dict(p_in=32, p_out=12, f_out=171, gap=2,
                     data=[0x55, 0xC3, 0x00, 0xFF, 0x81, 0x01, 0x7E]),
    "overflow": dict(p_in=12, p_out=120, f_out=0, gap=0,
                     data=list(range(0x30, 0x3C))),
}


def state(core):
    return dict(row=core.row, link=core.link, sr=core.sr, cnt=core.cnt,
                c2=core.c2, crc=core.crc, tcount=core.tcount,
                pinv=sum((b & 1) << i for i, b in enumerate(core.pinv)),
                tacc=core.tacc)


@cocotb.test()
async def chip_link(dut):
    case = os.environ.get("LINK_CASE", "bridge")
    c = CASES[case]

    rx, _ = P.stt_uart_rx(c["p_in"])
    tx, _ = P.stt_uart_tx(c["p_out"])
    tx.F = c["f_out"]
    wa = World([("rx", 1)])
    drv = UartDriver("rx", c["p_in"], [(b, True) for b in c["data"]],
                     gap_bits=c["gap"])
    wa.devices = [drv]
    wb = World([("tx", 1)])
    mon = UartMonitor("tx", c["p_out"] + c["f_out"] / 256)
    wb.devices = [mon]
    link = Link(rx, wb)
    cores = [rx, tx]
    worlds = [wa, wb]
    words = []
    for core in cores:
        wd, decoded = encode_rows(core.p)
        core.p, core.row = decoded, 0
        words.append(wd)

    # sim_only: this plan reads the host strobe and data on uio pins no slot
    # claims. On silicon the chip would drive them (SPEC 11.1); in this
    # testbench every input is its own net, so the logic test is unaffected.
    plan = PinPlan(sim_only=True)
    plan.read(0, 0, RX_PIN)
    plan.drive(1, 0, TX_PIN)
    plan.host_port(HOST_DOUT_PIN, HOST_STB_PIN, HOST_DIN_PIN)
    sel, NSEL = plan.chain([rx.p, tx.p] + [None] * (NSM - 2))

    cocotb.start_soon(Clock(dut.clk, PERIOD_NS, unit="ns").start())
    dut.ena.value = 1
    dut.ui_in.value = 0
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await settle(dut)

    for k, core in enumerate(cores):
        dut.uio_in.value = k << 5
        await settle(dut)
        await shift_ctl(dut, 1, config_word(core, link_in=1 if k == 1 else 0),
                        CFG_BITS, f"cfg m{k}")
        padded = list(words[k]) + [0] * (STT_ROWS - len(words[k]))
        bits = 0
        for i, word in enumerate(padded):
            bits |= word << (32 * i)
        await shift_ctl(dut, 0, bits, 32 * len(padded), f"imem m{k}")
    await shift_ctl(dut, 2, sel, NSEL, "pinsel")
    assert i_(dut.dbg_run, "dbg_run") == 1
    dut.uio_in.value = 0

    wa.resolve()
    dut.ui_in.value = wa.nets["rx"].value << RX_PIN
    await settle(dut)
    waited = 0
    while not i_(dut.dbg_en, "dbg_en"):
        await RisingEdge(dut.clk)
        await settle(dut)
        waited += 1
        assert waited < 20, "machines never started after run went high"

    for w in worlds:
        w.resolve()
        for nname, n in w.nets.items():
            if not w.history[nname]:
                w.history[nname].extend([n.value] * w.sync)

    # Host frames, round robin over machines 1 and 0: a write of 0xEE to the
    # linked machine 1 (must be ignored), then a read of machine 0 (must be
    # empty). Bit 15-k of the word goes out on clock k.
    host = dict(k=0, which=0, st=0)
    frames_m0 = 0

    limit = drv.end + 14 * (c["p_out"] + 1) * (len(c["data"]) + 2)
    for t in range(limit):
        link.begin()
        for w in worlds:
            w.t = t
            for d in w.devices:
                d.step(w)
            w.resolve()
        tx_before = len(wb.tx_fifo)
        rx_before = link.carried + link.dropped

        if host["k"] == 0:
            host["which"] ^= 1
            m = 1 if host["which"] else 0
            wr = 1 if m == 1 else 0
            host["word"] = (m << 13) | (wr << 12) | (0xEE << 4)
            host["st"] = 0
        k = host["k"]
        dut.uio_in.value = (1 << (HOST_STB_PIN - 8)) \
            | (((host["word"] >> (15 - k)) & 1) << (HOST_DIN_PIN - 8))
        await settle(dut)
        ob = (i_(dut.uio_out, "uio_out") >> (HOST_DOUT_PIN - 8)) & 1
        if k >= 12:
            host["st"] = (host["st"] << 1) | ob
        if k == FRAME - 1 and not host["which"]:
            frames_m0 += 1
            if (host["st"] >> 3) & 1:
                raise Divergence(f"cycle {t}: machine 0 reports rx_ne = 1, but "
                                 f"its pushes go down the link (SPEC 11.2)")
        pops = i_(dut.tx_pop, "tx_pop")
        pushes = i_(dut.rx_push, "rx_push")

        rx.step(wa)
        tx.step(wb)
        for w in worlds:
            w.resolve()
            for nname, n in w.nets.items():
                w.history[nname].append(n.value)
        popped = [0, tx_before - len(wb.tx_fifo)]
        pushed = [(link.carried + link.dropped + len(link.pending)) - rx_before,
                  0]
        link.end()
        host["k"] = (host["k"] + 1) % FRAME

        dut.ui_in.value = wa.nets["rx"].value << RX_PIN
        await RisingEdge(dut.clk)
        await settle(dut)

        raw = {f: i_(getattr(dut, "dbg_" + f), "dbg_" + f) for f in FIELDS}
        for m, core in enumerate(cores):
            rtl = {f: slice_of(raw[f], m, WIDTHS[f]) for f in FIELDS}
            rtl["pinv"] &= (1 << len(core.slots)) - 1 if core.slots else 0
            mdl = state(core)
            for f in FIELDS:
                if rtl[f] != mdl[f]:
                    raise Divergence(f"{case}: machine {m}: cycle {t}: {f} "
                                     f"differs -- RTL {rtl[f]} vs model {mdl[f]}"
                                     f"\n  RTL {rtl}\n  model {mdl}")
            if ((pops >> m) & 1) != popped[m]:
                raise Divergence(f"{case}: machine {m}: cycle {t}: tx_pop "
                                 f"{(pops >> m) & 1} vs model {popped[m]}")
            if ((pushes >> m) & 1) != pushed[m]:
                raise Divergence(f"{case}: machine {m}: cycle {t}: rx_push "
                                 f"{(pushes >> m) & 1} vs model {pushed[m]}")
        pin = i_(dut.uo_out, "uo_out") >> TX_PIN & 1
        if pin != tx.pinv[0]:
            raise Divergence(f"{case}: cycle {t}: tx pin {pin} vs model "
                             f"{tx.pinv[0]}")
        ovf = i_(dut.dbg_rx_ovf, "dbg_rx_ovf") & 1
        if ovf != int(rx.rx_ovf):
            raise Divergence(f"{case}: cycle {t}: machine 0 rx_ovf RTL {ovf} vs "
                             f"model {int(rx.rx_ovf)}")
        if len(mon.frames) >= len(c["data"]):
            break

    got = [b for b, ok in mon.frames if ok]
    dut._log.info(f"{case}: sent {[hex(b) for b in c['data']]}")
    dut._log.info(f"{case}: out  {[hex(b) for b in got]}  dropped "
                  f"{link.dropped}  rx_ovf {rx.rx_ovf}  host frames to m0 "
                  f"{frames_m0}")
    if case == "bridge":
        assert got == c["data"] and link.dropped == 0, "bridge lost bytes"
    else:
        assert link.dropped > 0 and rx.rx_ovf, "overflow case never overflowed"
        assert got[:5] == c["data"][:5], "first five bytes must survive"
