"""IRIG-B time code: decode it, and regenerate the second as a PPS pulse.

IRIG-B carries time of day on one wire at 100 bits a second. Each 10 ms bit
starts with a rising edge, and the pulse WIDTH is the symbol: 2 ms is a 0,
5 ms a 1, 8 ms a position marker. A frame is one second, 100 bits: bit 0 is
the reference marker Pr, bits 9, 19, ..., 99 are markers P1..P9, P0, and the
rest carry seconds, minutes, hours, day of year and year in BCD and seconds of
day in binary. Two markers in a row (P0 then Pr) mark the frame boundary, and
the RISING EDGE of Pr is the exact start of the second. Time-distribution
hardware uses it alongside PPS and PTP; trading firms have to timestamp
against a clock traceable to UTC.

One machine (30 rows) is the whole receiver:

  classify   a subroutine samples the line 4.5 ms and 7.5 ms after each
             rising edge (half a millisecond from every boundary) into a
             2-bit shift register: 00 is a 0, 10 a 1, 11 a marker.
  acquire    any two markers in a row: the second is Pr. LOCK goes high.
  track      count markers; after the frame's tenth (P0) the next rising
             edge IS the start of the second. That wait is a single row, so
             PPS rises a fixed few clocks after the edge -- the input
             synchronizer's delay and nothing else. The symbol is then
             checked: a marker confirms it; anything else drops LOCK and the
             machine re-acquires.
  data       every symbol after Pr goes to the host as 0, 2 or 3.

LOCK is driven on a uio pin and read back through the pad, which is how the
program knows which state it is in.

Simulated at 500 kHz, not 45 MHz: one IRIG-B second is 45 million clocks at
45 MHz, too many for an RTL simulation. The rows are identical at any clock;
only the timer period (0.5 ms) changes.

    python3 scripts/stt_build.py examples/irig_b.py --rtl
"""
import os
from bisect import bisect_right

from stt import Row, SttCore, SttProgram

NAME = "irig_b"
CLOCK_HZ = 500_000
IRIG_PIN = 0                    # ui_in[0]
PPS_PIN = 0                     # uo_out[0]
LOCK_PAD = 9                    # uio[1]: LOCK, read back as in1
LOCK_OUT = 1                    # uo_out[1]: a copy of LOCK for a probe
TICK_HZ = 2000                  # 0.5 ms timer tick
SCENARIOS = ["lock", "glitch"]
# 2026-12-31 23:59:58 UTC: the run crosses midnight into a new year.
START = dict(year=26, day=365, h=23, m=59, s=58)


# ---- the program -------------------------------------------------------------
def program():
    def classify_call(name, nxt, back):
        return Row(name, "always", "T1", nxt, act=["call", "trst", "cload"])
    return SttProgram([
        # Main symbol path.
        Row("WL",   "in0l",   "WH",   "WL"),
        Row("WH",   "in0h",   "CALL", "WH"),
        Row("CALL", "always", "T1",   "D1",  act=["call", "trst", "cload"]),
        # Dispatch on the 2-bit result: srbit is the level at 4.5 ms.
        Row("D1",   "srbit",  "D2",   "Z",   act=["push"]),      # pushes 2 or 3
        Row("Z",    "always", "WL",          act=["push"]),      # pushes 0
        Row("D2",   "always", "D3",          act=["shift"]),     # now: level at 7.5 ms
        Row("D3",   "srbit",  "MARK", "WL"),
        # A marker. Locked (LOCK reads back high): count it.
        Row("MARK", "in1h",   "LM",   "UWL"),
        Row("LM",   "c2z",    "PWL",  "LMD"),                    # that was P0
        Row("LMD",  "always", "WL",          act=["c2dec"]),
        # Unlocked: is the NEXT symbol a marker too? Then it is Pr.
        Row("UWL",  "in0l",   "UWH",  "UWL"),
        Row("UWH",  "in0h",   "UCALL", "UWH"),
        Row("UCALL", "always", "T1",  "UD1", act=["call", "trst", "cload"]),
        Row("UD1",  "srbit",  "UD2",  "WL"),
        Row("UD2",  "always", "UD3",         act=["shift"]),
        Row("UD3",  "srbit",  "OK",   "WL"),
        # Locked, after P0: the next rising edge is the start of the second.
        # One row waits for it, so PPS rises a fixed delay after the edge.
        Row("PWL",  "in0l",   "PWH",  "PWL"),
        Row("PWH",  "in0h",   "PCALL", "PWH", pins={0: "hi"}),
        Row("PCALL", "always", "T1",  "PD1", act=["call", "trst", "cload"]),
        Row("PD1",  "srbit",  "PD2",  "FAIL"),
        Row("PD2",  "always", "PD3",         act=["shift"]),
        Row("PD3",  "srbit",  "OK",   "FAIL"),
        # Pr confirmed: count the ten markers to come. Or not: drop LOCK.
        Row("OK",   "always", "WL",          act=["c2load"], pins={1: "hi"}),
        Row("FAIL", "always", "WL",          pins={1: "lo"}),
        # The classifier subroutine. Ticks are 0.5 ms; cnt counts them.
        Row("T1",   "tmr",    "C1",   "T1",  act=["cdec"]),
        Row("C1",   "cz",     "S1",   "T1",  pins={0: "lo"}),    # PPS ends here
        Row("S1",   "always", "T2",          act=["shift", "cload_b"]),   # 4.5 ms
        Row("T2",   "tmr",    "C2",   "T2",  act=["cdec"]),
        Row("C2",   "cz",     "S2",   "T2"),
        Row("S2",   "always", "ret",         act=["shift"]),     # 7.5 ms
    ])


def period(clock_hz):
    x = clock_hz / TICK_HZ
    p, f = int(x), round((x - int(x)) * 256)
    return (p + 1, 0) if f == 256 else (p, f)


def core(clock_hz):
    p, f = period(clock_hz)
    return SttCore(program(), slots=[("pps", "pp"), ("lock", "pp")],
                   ins=["irig", "lock"], period=p, period_frac=f,
                   shift="left", fill="in0", sr_width=2,
                   cload=(9, 6, 0), c2load=9, init_pins=[0, 0])


# ---- an IRIG-B source, written here from the format --------------------------
def bcd_bits(value, weights):
    """Little-endian BCD: units digit on the first weights, then tens..."""
    out, digits = [], []
    while value or not digits:
        digits.append(value % 10)
        value //= 10
    return digits


def frame_symbols(year, day, h, m, s):
    """100 symbols: 'M' marker, 0 or 1."""
    sym = [0] * 100
    for k in (0, 9, 19, 29, 39, 49, 59, 69, 79, 89, 99):
        sym[k] = "M"

    def put(value, positions):
        for i, pos in enumerate(positions):
            sym[pos] = (value >> i) & 1
    put(s % 10, [1, 2, 3, 4]);        put(s // 10, [6, 7, 8])
    put(m % 10, [10, 11, 12, 13]);    put(m // 10, [15, 16, 17])
    put(h % 10, [20, 21, 22, 23]);    put(h // 10, [25, 26])
    put(day % 10, [30, 31, 32, 33]);  put(day // 10 % 10, [35, 36, 37, 38])
    put(day // 100, [40, 41])
    put(year % 10, [50, 51, 52, 53]); put(year // 10, [55, 56, 57, 58])
    sbs = h * 3600 + m * 60 + s
    put(sbs & 0x1FF, [80, 81, 82, 83, 84, 85, 86, 87, 88])
    put(sbs >> 9, [90, 91, 92, 93, 94, 95, 96, 97])
    return sym


def advance(t):
    t = dict(t)
    t["s"] += 1
    if t["s"] == 60:
        t["s"], t["m"] = 0, t["m"] + 1
    if t["m"] == 60:
        t["m"], t["h"] = 0, t["h"] + 1
    if t["h"] == 24:
        t["h"], t["day"] = 0, t["day"] + 1
    if t["day"] == 366:                       # 2026 is not a leap year
        t["day"], t["year"] = 1, t["year"] + 1
    return t


def world(scenario, clock_hz):
    """Edges (clock, level), the Pr start clocks, and the times sent."""
    bit = clock_hz / 100
    widths = {0: 0.2, 1: 0.5, "M": 0.8}
    first = 37 if scenario == "lock" else 90        # join mid-frame
    nframes = 4 if scenario == "lock" else 6
    t, times, frames = START, [], []
    for _ in range(nframes):
        times.append(t)
        frames.append(frame_symbols(t["year"], t["day"], t["h"], t["m"], t["s"]))
        t = advance(t)
    if scenario == "glitch":
        frames[2][99] = 1                       # frame 2's P0 arrives as a 1
    edges, pr, k = [], [], 0
    t0 = 0.05 * clock_hz
    for f, sym in enumerate(frames):
        for i, v in enumerate(sym):
            if f == 0 and i < first:
                continue
            start = t0 + k * bit
            if i == 0:
                pr.append((round(start), f))
            edges.append((round(start), 1))
            edges.append((round(start + widths[v] * bit), 0))
            k += 1
    return edges, pr, times, frames, round(t0 + k * bit)


def build(clock_hz=CLOCK_HZ):
    scenario = os.environ.get("STT_SCENARIO", SCENARIOS[0])
    edges, pr, times, frames, end = world(scenario, clock_hz)
    ts = [e[0] for e in edges]
    vs = [e[1] for e in edges]

    def stimulus(t):
        i = bisect_right(ts, t)
        return {IRIG_PIN: vs[i - 1] if i else 0}

    return dict(
        machines=[dict(core=core(clock_hz))],
        drive=[(0, 0, PPS_PIN), (0, 1, LOCK_PAD), (0, 1, LOCK_OUT)],
        read=[(0, 0, IRIG_PIN), (0, 1, LOCK_PAD)],
        stimulus=stimulus,
        host_read={0: 0},
        watch={"pps": PPS_PIN, "lock": LOCK_OUT},
        cycles=end + int(0.02 * clock_hz),
    )


# ---- the check ---------------------------------------------------------------
def check(trace, clock_hz=CLOCK_HZ):
    scenario = os.environ.get("STT_SCENARIO", SCENARIOS[0])
    edges, pr, times, frames, end = world(scenario, clock_hz)
    pps, lock = trace["pps"], trace["lock"]
    rises = [t for t in range(1, len(pps)) if pps[t] and not pps[t - 1]]
    lock_on = [t for t in range(1, len(lock)) if lock[t] and not lock[t - 1]]
    lock_off = [t for t in range(1, len(lock)) if not lock[t] and lock[t - 1]]
    # Each PPS rise belongs to the latest IRIG rising edge before it.
    rise_edges = sorted(t for t, v in edges if v == 1)
    pr_at = {t: f for t, f in pr}
    matched, latencies, spurious = [], set(), []
    for r in rises:
        i = bisect_right(rise_edges, r) - 1
        e = rise_edges[i] if i >= 0 else None
        if e is not None and e in pr_at:
            matched.append(pr_at[e])
            latencies.add(r - e)
        else:
            spurious.append(r)
    # Every Pr after the first lock must have produced a PPS rise -- except,
    # in the glitch scenario, the one the corrupted P0 hid.
    if not lock_on:
        return False, f"{scenario}: never locked"
    first_lock = lock_on[0]
    due = [f for t, f in pr if t > first_lock]
    missed = [f for f in due if f not in matched]
    if scenario == "glitch":
        # Frame 3's Pr follows the bad P0, so it gets no PPS; LOCK drops and
        # re-acquisition confirms frame 4's Pr only once it has passed. The
        # PPS is back on frame 5.
        want_missed = [3, 4]
        ok = (missed == want_missed and 5 in matched and len(spurious) == 1
              and len(lock_off) == 1 and lock_off[0] > spurious[0]
              and len(lock_on) == 2)
        extra = (f"; the corrupted P0 cost the PPS of frames 3 and 4, caused 1 unconfirmed "
                 f"pulse which LOCK withdrew {((lock_off[0] - spurious[0]) / clock_hz * 1e3) if lock_off and spurious else 0:.2f} ms "
                 f"later, and LOCK came back at frame {pr_at.get(max(t for t, f in pr if t < lock_on[-1]), '?') if len(lock_on) > 1 else '?'}")
    else:
        ok = not missed and not spurious and not lock_off
        extra = ""
    lat = sorted(latencies)
    ok = ok and len(lat) == 1
    # The data: symbols pushed to the host, decoded back into time.
    rx = list(trace.get("host_rx", {}).get(0) or trace.get("host_rx", {}).get("0") or [])
    decoded = decode_frames(rx)
    want = [frame_symbols(t["year"], t["day"], t["h"], t["m"], t["s"]) for t in times]
    good = [d for d in decoded if d in want]
    msg = (f"{scenario}: locked at {first_lock / clock_hz * 1e3:.1f} ms; PPS on "
           f"{len(matched)} second(s), {lat} clock(s) after the Pr edge"
           f" ({', '.join(f'{1e9 * l / 45e6:.0f} ns' for l in lat)} at 45 MHz); "
           f"{len(spurious)} unconfirmed pulse(s){extra}; host decoded "
           f"{len(decoded)} full frame(s): {', '.join(fmt(d) for d in decoded)}")
    ok = ok and decoded and len(good) == len(decoded)
    return bool(ok), msg


def decode_frames(rx):
    """Symbols arrive as 0, 2 (one) or 3 (marker), symbol 1 onward of each
    locked frame. A full frame is 99 of them ending in the P0 marker, with
    markers exactly at 9, 19, ..."""
    sym = [{0: 0, 2: 1, 3: "M"}.get(v & 3, "?") for v in rx]
    out = []
    i = 0
    while i + 99 <= len(sym):
        chunk = ["M"] + sym[i:i + 99]
        if all(chunk[k] == "M" for k in (9, 19, 29, 39, 49, 59, 69, 79, 89, 99)) \
                and chunk[1:9].count("M") == 0:
            out.append(chunk)
            i += 99
        else:
            i += 1
    return out


def fmt(sym):
    def val(pos):
        return sum((sym[p] == 1) << i for i, p in enumerate(pos))
    s = val([1, 2, 3, 4]) + 10 * val([6, 7, 8])
    m = val([10, 11, 12, 13]) + 10 * val([15, 16, 17])
    h = val([20, 21, 22, 23]) + 10 * val([25, 26])
    d = val([30, 31, 32, 33]) + 10 * val([35, 36, 37, 38]) + 100 * val([40, 41])
    y = val([50, 51, 52, 53]) + 10 * val([55, 56, 57, 58])
    return f"20{y:02d} day {d} {h:02d}:{m:02d}:{s:02d}"
