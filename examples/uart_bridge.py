"""A UART baud-rate converter: two machines and a link, no host in the path.

Machine 0 runs the reference UART receiver at BAUD_IN on ui_in[0]; machine 1
runs the reference UART transmitter at BAUD_OUT on uo_out[0]. `link_in` on
machine 1 routes machine 0's `push` straight into machine 1's TX FIFO
(SPEC 9.1), so no byte ever passes through the host. Neither program knows it
is linked: both are the unmodified references from isa_bench/programs.py.

Both rates use the fractional period (SPEC 8.4.1): a bit lasts P + F/256
clocks on average, so 1 Mbaud at 50 MHz is exactly 50 clocks and 3 Mbaud is
16.67 -- P = 16, F = 171 -- where an integer period would be 4% off.

Try: change BAUD_OUT below 1/10 of BAUD_IN's byte rate and watch the link
overflow (SPEC 9.1's rate rule); check() then fails on lost bytes.
"""
import programs as P

NAME = "uart_bridge"
CLOCK_HZ = 50_000_000
BAUD_IN = 1_000_000
BAUD_OUT = 3_000_000
RX_PIN, TX_PIN = 0, 0          # ui_in[0] in, uo_out[0] out
DATA = [0x48, 0x69, 0x21, 0x00, 0xFF, 0x55, 0xA5]       # "Hi!" and edge cases


def period(clock_hz, baud):
    x = clock_hz / baud
    p, f = int(x), round((x - int(x)) * 256)
    return (p + 1, 0) if f == 256 else (p, f)


def build(clock_hz=CLOCK_HZ):
    p_in, f_in = period(clock_hz, BAUD_IN)
    p_out, f_out = period(clock_hz, BAUD_OUT)
    rx, _ = P.stt_uart_rx(p_in)
    tx, _ = P.stt_uart_tx(p_out)
    rx.F, tx.F = f_in, f_out
    bit_in = clock_hz / BAUD_IN

    # The far end: a UART sending DATA at BAUD_IN, bit edges at exact
    # multiples of the real bit time, one idle bit between frames.
    edges, k = [], 0
    for b in DATA:
        for lvl in [0] + [(b >> i) & 1 for i in range(8)] + [1, 1]:
            edges.append((round(40 + k * bit_in), lvl))
            k += 1

    def stimulus(t):
        lvl = 1
        for s, v in edges:
            if s > t:
                break
            lvl = v
        return {RX_PIN: lvl}

    return dict(
        machines=[dict(core=rx, link_in=0), dict(core=tx, link_in=1)],
        drive=[(1, 0, TX_PIN)],
        read=[(0, 0, RX_PIN), (0, 1, RX_PIN)],
        stimulus=stimulus,
        watch={"tx": TX_PIN},
        cycles=int(40 + k * bit_in + 30 * clock_hz / BAUD_OUT),
    )


def check(trace, clock_hz=CLOCK_HZ):
    bit = clock_hz / BAUD_OUT
    s = trace["tx"]
    got, t = [], 1
    while t < len(s):
        if s[t - 1] == 1 and s[t] == 0:
            mids = [int(t + (i + 0.5) * bit) for i in range(10)]
            if mids[-1] >= len(s):
                break
            bits = [s[m] for m in mids]
            if bits[0] == 0 and bits[9] == 1:
                got.append(sum(b << i for i, b in enumerate(bits[1:9])))
            t = mids[-1]
        t += 1
    p_in, f_in = period(clock_hz, BAUD_IN)
    p_out, f_out = period(clock_hz, BAUD_OUT)
    return got == DATA, (f"in P{p_in} F{f_in}, out P{p_out} F{f_out}: "
                         f"{[hex(b) for b in got]} (sent {[hex(b) for b in DATA]})")
