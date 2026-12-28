"""WS2812 ("NeoPixel") LED data: a protocol this chip was not designed for.

Nothing in the RTL, the instruction set or the reference program set knows
about WS2812. It is one wire, no clock, and each bit is a high pulse whose
WIDTH carries the value, inside a fixed 1.25 us cell:

            datasheet (WS2812B)      this program at 50 MHz
    T0H     0.40 us +/- 0.15         0.40-0.44 us  (20-22 cycles)
    T0L     0.85 us +/- 0.15         0.76-0.80 us  (38-40 cycles)
    T1H     0.80 us +/- 0.15         0.76-0.80 us  (38-40 cycles)
    T1L     0.45 us +/- 0.15         0.40-0.44 us  (20-22 cycles)
    cell    1.25 us +/- 0.60         1.20 us       (60 cycles)
    reset   low > 50 us              the host stops sending

Bytes come from the host through the TX FIFO, MSB first, in the order the
LEDs want them (G, R, B per LED). The timer ticks every 0.4 us; a bit is three
ticks, and the shift register's top bit decides whether the line falls after
the first tick or the second. Ten rows of the 32 available.

Edit, check, simulate, emit:

    python3 scripts/stt_build.py examples/ws2812.py            # check + model sim
    python3 scripts/stt_build.py examples/ws2812.py --rtl      # same, on the RTL
    python3 scripts/stt_build.py examples/ws2812.py --emit build/ws2812
"""
from stt import Row, SttCore, SttProgram

NAME = "ws2812"
CLOCK_HZ = 50_000_000
LED_PIN = 0               # uo_out[0]

# Two LEDs' worth of colour: G R B, G R B.
HOST_BYTES = {0: [0x00, 0xFF, 0x00, 0x81, 0x18, 0xA5]}


def program():
    return SttProgram([
        # Wait for a byte. Load it, start the bit's high phase, start the grid.
        Row("IDLE",  "fifo",   "H1",   pins={0: "hi"}, act=["load", "cload", "trst"]),
        # First 0.4 us high. Count the bit.
        Row("H1",    "tmr",    "CHK",  act=["cdec"]),
        # A 1 stays high for a second tick; a 0 falls now.
        Row("CHK",   "srbit",  "H2",   f="Z0"),
        Row("H2",    "tmr",    "L1",   pins={0: "lo"}),
        Row("Z0",    "always", "W0",   pins={0: "lo"}),
        Row("W0",    "tmr",    "L1"),
        # Last tick of the cell, low.
        Row("L1",    "tmr",    "ENDB"),
        # Byte done? Then the next byte, or idle. Otherwise the next bit.
        Row("ENDB",  "cz",     "MORE", f="NB"),
        Row("NB",    "always", "H1",   pins={0: "hi"}, act=["shift"]),
        Row("MORE",  "fifo",   "H1",   f="IDLE", pins={0: "hi"}, act=["load", "cload"]),
    ])


def build(clock_hz=CLOCK_HZ):
    """What stt_build.py needs: the machines, and where their pins go."""
    tick = round(0.4e-6 * clock_hz)
    core = SttCore(program(), slots=[("led", "pp")], ins=(), period=tick,
                   shift="left", fill="0", sr_width=8, cload=(8, 0, 0),
                   init_pins=[0])
    return dict(
        machines=[dict(core=core, link_in=0)],
        drive=[(0, 0, LED_PIN)],          # (machine, slot, pin)
        read=[],                          # (machine, input, pin)
        host_bytes=HOST_BYTES,
        watch={"led": LED_PIN},
        cycles=6000,                      # host writes go through a 16-clock port
    )


def decode(levels, clock_hz=CLOCK_HZ):
    """What a WS2812 would read from a line, one level per clock. A high pulse
    longer than 0.6 us is a 1 (the part's own threshold sits between T0H and
    T1H). Returns (bytes, list of (high, low) widths in cycles)."""
    bits, widths = [], []
    t, n = 0, len(levels)
    while t < n:
        if levels[t] == 1 and (t == 0 or levels[t - 1] == 0):
            h = t
            while h < n and levels[h] == 1:
                h += 1
            low = h
            while low < n and levels[low] == 0 and low - h < 0.05e-3 * clock_hz:
                low += 1
            widths.append((h - t, low - h))
            bits.append(1 if (h - t) > 0.6e-6 * clock_hz else 0)
            t = h
        t += 1
    out = [sum(b << (7 - i) for i, b in enumerate(bits[k:k + 8]))
           for k in range(0, len(bits) - 7, 8)]
    return out, widths


def check(trace, clock_hz=CLOCK_HZ):
    """Pass/fail for stt_build.py: the bytes a WS2812 would latch, and every
    pulse inside the datasheet window."""
    got, widths = decode(trace["led"], clock_hz)
    want = HOST_BYTES[0]
    us = 1e6 / clock_hz
    bad = []
    for i, (hi, lo) in enumerate(widths[:-1]):        # last low runs to reset
        one = hi * us > 0.6
        th, tl = (0.80, 0.45) if one else (0.40, 0.85)
        if abs(hi * us - th) > 0.15 or abs(lo * us - tl) > 0.15:
            bad.append(f"bit {i}: high {hi * us:.2f} us, low {lo * us:.2f} us")
    ok = got == want and not bad
    msg = (f"latched {[hex(b) for b in got]} (sent {[hex(b) for b in want]}); "
           f"high widths {sorted(set(h for h, _ in widths))} cycles"
           + ("" if not bad else f"; out of spec: {bad[:3]}"))
    return ok, msg
