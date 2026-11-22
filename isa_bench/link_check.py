"""Gate: SPEC 8.4.1 (fractional period) and SPEC 9.1 (links), in the models.

Neither is in rtl2 yet. This is the authoritative half (SPEC 0): what the RTL
will be held to in lockstep once it exists.

Fractional period
  T1  the k-th tick after a reload lands at k*P + floor((k-1)*F/256), every
      period is P or P+1, swept over P and F
  T2  F = 0 is SPEC 8.4 exactly (the free-running sequence is unchanged)
  T3  uart_tx, unmodified, transmits at a fractional rate and a receiver
      sampling at P + F/256 decodes it; every bit is P or P+1 cycles
  T4  trst re-phases: two frames sent after different idle gaps have
      identical edge spacing

Links
  L1  visibility: a byte pushed in cycle n is seen by `fifo` in cycle n+1
  L2  full is judged at the start of the cycle: a pop does not make room
      for a push in the same cycle
  L3  uart_rx -> uart_tx at a different baud: a bridge, both programs
      unmodified
  L4  usb_rx -> uart_tx: a USB low-speed sniffer that prints over UART, at
      the rates a 50 MHz clock gives with the fractional timer
  L5  the rate rule: a downstream machine too slow loses bytes, the first
      five arrive intact, and the UPSTREAM machine's rx_ovf is set
  L6  stepping order does not leak into behaviour (L3 and L4 run both ways)
"""
import sys

import programs as P
from devices import UartDriver, UartMonitor
from link import Link, run_linked, DEPTH
from stt import Row, SttProgram, SttCore
from world import World
from usb_rx_check import expected as usb_expected, IDLE_BITS

FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def idle_core(period, frac):
    """A machine whose program never touches the timer."""
    prog = SttProgram([Row("A", "always", "A")])
    return SttCore(prog, slots=[], period=period, period_frac=frac)


def ticks(core, n_cycles):
    w = World([])
    out = []
    for t in range(n_cycles):
        if core.tcount == 0:
            out.append(t)
        core.step(w)
    return out


# ------------------------------------------------------------ T1, T2
def t1_t2():
    print("T1/T2  tick placement")
    bad = 0
    for per in (1, 2, 3, 7, 10, 16, 33, 255):
        for F in (0, 1, 85, 107, 128, 171, 255):
            tk = ticks(idle_core(per, F), per * 300 + 600)
            # From reset tcount = P-1, which is the state the cycle after a
            # trst leaves, so the reload is at cycle -1.
            for k, t in enumerate(tk, start=1):
                if t != k * per + ((k - 1) * F) // 256 - 1:
                    bad += 1
                    break
            gaps = {b - a for a, b in zip(tk, tk[1:])}
            if not gaps <= {per, per + 1} or (F == 0 and gaps != {per}):
                bad += 1
    check(bad == 0, "k-th tick = k*P + floor((k-1)F/256) and every period is "
                    "P or P+1, over 56 (P, F) pairs")
    seq = [idle_core(4, 0) for _ in range(1)][0]
    got = []
    w = World([])
    for _ in range(8):
        got.append(seq.tcount)
        seq.step(w)
    check(got == [3, 2, 1, 0, 3, 2, 1, 0], f"F = 0 free-runs as SPEC 8.4: {got}")


# ------------------------------------------------------------ T3, T4
def uart_tx_frac(per, F, data, gaps=None):
    core, _ = P.stt_uart_tx(per)
    core.F = F                      # builders take P only; the field is new
    w = World([("tx", 1)])
    eff = per + F / 256
    mon = UartMonitor("tx", eff)
    if gaps is None:
        w.devices = [mon]
        w.tx_fifo.extend(data)
    else:
        # Feed one byte at a time after a given idle gap, to vary the phase
        # of tacc at the frame start if trst did NOT clear it.
        state = {"i": 0, "at": gaps[0]}

        class Feeder:
            def step(self, w):
                i = state["i"]
                if i < len(data) and w.t == state["at"]:
                    w.tx_fifo.append(data[i])
                    state["i"] = i + 1
                    if i + 1 < len(gaps):
                        state["at"] = w.t + int(12 * eff) + gaps[i + 1]
        w.devices = [Feeder(), mon]
    edges, starts = [], []
    prev = 1
    for t in range(int(14 * eff * len(data)) + 2000):
        w.t = t
        for d in w.devices:
            d.step(w)
        w.resolve()
        core.step(w)
        w.resolve()
        v = w.value("tx")
        if v != prev:
            edges.append(t)
            if v == 0 and mon.start is None:
                starts.append(t)        # a start bit begins: frame start
        prev = v
        for name, n in w.nets.items():
            w.history[name].append(n.value)
        if len(mon.frames) >= len(data):
            break
    return [b for b, ok in mon.frames if ok], edges, starts


def on_grid(edges, starts, per, F):
    """Every edge inside a frame is a bit boundary exactly where SPEC 8.4.1
    puts it: s + k*P + floor((k-1)*F/256) from the frame start s, k = 1..9.
    (The run from a stop bit to the next start bit is not a bit cell: the
    IDLE row re-arms one cycle after the stop tick, at F = 0 too.)"""
    grid = {k * per + ((k - 1) * F) // 256 for k in range(1, 10)}
    for s in starts:
        inside = [e - s for e in edges if s < e < s + 9 * (per + 1) + 1]
        if not set(inside) <= grid:
            return False
    return bool(starts)


def t3_t4():
    print("T3/T4  uart_tx at a fractional rate")
    data = [0x55, 0x00, 0xFF, 0xA3, 0x01, 0x80, 0x7E]
    for per, F, what in ((16, 171, "3 Mbaud at 50 MHz"),
                         (10, 107, "1.5 Mbit/s at 15.625 MHz"),
                         (434, 7, "115200 at 50 MHz")):
        got, edges, starts = uart_tx_frac(per, F, data)
        check(got == data, f"P={per} F={F} ({what}): decoded at P+F/256 = "
                           f"{per + F / 256:.4f}: {[hex(b) for b in got]}")
        # Inside a frame (edges closer than a stop bit + idle apart).
        check(on_grid(edges, starts, per, F),
              f"P={per} F={F}: every edge in all {len(starts)} frames is at "
              f"k*P + floor((k-1)F/256) from the frame start")
    # T4: frames after different idle gaps.
    got, edges, _ = uart_tx_frac(16, 171, [0x55, 0x55, 0x55], gaps=[3, 0, 37])
    # 0x55 framed 8N1 is start 0, then 1010 1010, then stop 1: ten edges per
    # frame, the first the start bit's falling edge.
    frames = [edges[i:i + 10] for i in range(0, len(edges), 10)]
    spacing = [tuple(e - f[0] for e in f) for f in frames]
    check(got == [0x55] * 3 and len(set(spacing)) == 1,
          f"trst re-phases: {len(frames)} frames after idle gaps 3, 0, 37 have "
          f"identical edge spacing")


# ------------------------------------------------------------ L1, L2
def l1():
    print("L1  a pushed byte is visible the next cycle")
    up = SttCore(SttProgram([
        Row("A", "always", "B", act=["loadk"]),
        Row("B", "always", "C", act=["push"]),      # cycle 1
        Row("C", "always", "C"),
    ]), slots=[], period=4, loadk=0x5A)
    dn = SttCore(SttProgram([
        Row("W", "fifo", "G"),
        Row("G", "always", "G", act=["load"]),
    ]), slots=[], period=4)
    for order in ([0, 1], [1, 0]):
        u, d = SttCore.__new__(SttCore), SttCore.__new__(SttCore)
        u.__dict__ = dict(up.__dict__)
        d.__dict__ = dict(dn.__dict__)
        wu, wd = World([]), World([])
        link = Link(u, wd)
        rows = []
        run_linked([(wu, [u]), (wd, [d])], [link], 4,
                   lambda t: rows.append(d.row) and False, order=order)
        # d.row after each cycle: W(0) W(0) G(1) G(1): fifo first true in
        # cycle 2, the cycle after the push.
        check(rows == [0, 0, 1, 1] and d.sr == 0x5A,
              f"order {order}: downstream row after each cycle {rows}, sr "
              f"{d.sr:#x}")


def l2():
    print("L2  full is judged at the start of the cycle")
    up = SttCore(SttProgram([Row("A", "always", "A")]), slots=[], period=4)
    w = World([])
    link = Link(up, w)
    link.q.extend([1, 2, 3, 4])
    link.begin()
    w.tx_fifo.popleft()                 # downstream pops this cycle
    link.push(up, 5)                    # upstream pushes this cycle
    link.end()
    check(list(link.q) == [2, 3, 4] and up.rx_ovf and link.dropped == 1,
          f"pop and push in one cycle on a full link: push dropped, rx_ovf set "
          f"({list(link.q)})")
    link.begin()
    link.push(up, 6)
    link.end()
    check(list(link.q) == [2, 3, 4, 6], "next cycle there is room")


# ------------------------------------------------------------ L3
def uart_bridge(p_in, p_out, data, order=None, f_out=0, gap_bits=2):
    rx, _ = P.stt_uart_rx(p_in)
    tx, _ = P.stt_uart_tx(p_out)
    tx.F = f_out
    wa = World([("rx", 1)])
    drv = UartDriver("rx", p_in, [(b, True) for b in data], gap_bits=gap_bits)
    wa.devices = [drv]
    wb = World([("tx", 1)])
    mon = UartMonitor("tx", p_out + f_out / 256)
    wb.devices = [mon]
    link = Link(rx, wb)
    trace = []
    limit = drv.end + 14 * (p_out + 1) * (len(data) + 2)

    def done(t):
        trace.append(wb.value("tx"))
        return len(mon.frames) >= len(data) or (t > drv.end and not link.q
                                                and tx.row == 0
                                                and t > drv.end + 12 * p_out)
    run_linked([(wa, [rx]), (wb, [tx])], [link], limit, done, order=order)
    return [b for b, ok in mon.frames if ok], rx, link, trace


def l3():
    print("L3  uart_rx -> uart_tx, a baud-rate bridge")
    data = [0x55, 0xC3, 0x00, 0xFF, 0x81, 0x01, 0x7E]
    got, rx, link, ta = uart_bridge(32, 12, data)
    check(got == data and not rx.rx_ovf,
          f"slow in (P=32), fast out (P=12): {[hex(b) for b in got]}")
    got2, _, _, tb = uart_bridge(32, 12, data, order=[1, 0])
    check(got2 == got and ta == tb, "L6: same bytes and same tx waveform with "
                                    "the machines stepped in the other order")


# ------------------------------------------------------------ L4
def l4(order=None):
    usb_p, usb_f = 33, 85           # 1.5 Mbit/s at 50 MHz, SPEC 8.4.1
    out_p, out_f = 16, 171          # 3 Mbaud at 50 MHz
    packets = [(0x2D, 0x000), (0xE1, 0x3A | (0xA << 7)), (0x69, 0x7FF),
               (0x69, 0x001)]
    src, _ = P.stt_usb_1pin(usb_p)
    rx, _ = P.stt_usb_rx(usb_p)
    src.F = rx.F = usb_f
    tx, _ = P.stt_uart_tx(out_p)
    tx.F = out_f
    wa = World([("dp", 0), ("dm", 1), ("dec", 0)])
    eff = usb_p + usb_f / 256
    per_pkt = int((36 + IDLE_BITS) * eff)

    class UsbHost:
        def step(self, w):
            if w.t % per_pkt == 0 and w.t // per_pkt < len(packets):
                pid, field = packets[w.t // per_pkt]
                w.tx_fifo.extend([pid, field & 0xFF, field >> 8])
    wa.devices = [UsbHost()]
    wb = World([("tx", 1)])
    mon = UartMonitor("tx", out_p + out_f / 256)
    wb.devices = [mon]
    link = Link(rx, wb)
    want = [b for pid, f in packets for b in usb_expected(pid, f)]
    trace = []

    def done(t):
        trace.append(wb.value("tx"))
        return len(mon.frames) >= len(want)
    run_linked([(wa, [src, rx]), (wb, [tx])], [link],
               per_pkt * (len(packets) + 2), done, order=order)
    return [b for b, ok in mon.frames if ok], want, rx, trace


def l4_run():
    print("L4  usb_rx -> uart_tx: a USB low-speed sniffer that prints over UART")
    got, want, rx, ta = l4()
    check(got == want and not rx.rx_ovf,
          f"4 tokens, 16 bytes, USB at P=33 F=85 into UART at P=16 F=171: "
          f"{'match' if got == want else [hex(b) for b in got]}")
    got2, _, _, tb = l4(order=[1, 0])
    check(got2 == got and ta == tb, "L6: same result with stepping order reversed")


# ------------------------------------------------------------ L5
def l5():
    print("L5  the rate rule: a downstream machine that is too slow")
    data = list(range(0x30, 0x3C))              # 12 bytes back to back
    got, rx, link, _ = uart_bridge(12, 120, data, gap_bits=0)
    in_order = all(a < b for a, b in zip(got, got[1:]))
    check(got[:DEPTH + 1] == data[:DEPTH + 1] and in_order and rx.rx_ovf
          and link.dropped == len(data) - len(got) > 0,
          f"in at P=12, out at P=120: {len(got)} of {len(data)} delivered, the "
          f"first {DEPTH + 1} intact, the rest a subsequence, {link.dropped} "
          f"dropped, upstream rx_ovf={rx.rx_ovf}")


def main():
    t1_t2()
    t3_t4()
    l1()
    l2()
    l3()
    l4_run()
    l5()
    if FAILS:
        print(f"\nFAIL: {len(FAILS)} check(s)")
        return 1
    print("\nOK: fractional period and links behave as SPEC 8.4.1 and 9.1 say, "
          "in the models")
    return 0


if __name__ == "__main__":
    sys.exit(main())
