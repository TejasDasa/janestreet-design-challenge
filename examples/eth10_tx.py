"""10BASE-T Ethernet transmit, straight from two pins.

10BASE-T sends Manchester-coded bits at 10 Mbit/s on a differential pair:
each 100 ns bit is two halves, the first the complement of the bit and the
second the bit itself, least significant bit of each byte first. Between
frames the line is idle except for a 100 ns positive "normal link pulse"
every 16 ms, which is what makes the far end's link light come on.

At a 40 MHz clock a bit is exactly 4 clocks, so a half-bit is exactly 2 and
there is no rounding jitter at all. One machine does the whole thing with the
D+/D- pair slot (SPEC 7), which drives both wires in one row:

    pair "sr"  -> (TD-, TD+) = (bit, NOT bit): the first half
    pair "tgl" -> both inverted:               the second half
    pair "d0"  -> TD+ high, TD- low:           positive, for link pulses
    pair "lo"  -> both low:                    idle (0 V differential)

Per bit, four rows, one per clock: drive the first half, shift, drive the
second half, test. The eighth bit of each byte is unrolled so that its last
row asks whether another byte is queued; the byte boundary then costs no
extra clock, because the next row loads the next byte AND drives its first
half-bit. If nothing is queued, the frame is over: the line is held
positive for at least 250 ns (the end-of-frame idle, TP_IDL) and then
released.

The host supplies the whole frame -- preamble, start delimiter, addresses,
payload and the CRC-32 frame check sequence. The chip's CRC unit is 16 bits
wide, so the FCS is the host's job. The host has to keep up: one byte every
32 clocks (3.2 us), for the whole frame.

    python3 scripts/stt_build.py examples/eth10_tx.py --rtl

check() decodes the pins as a 10BASE-T receiver would, in nanoseconds, and
checks the preamble, the delimiter, the CRC-32, the end-of-frame idle and
the link pulses' width and spacing.
"""
import os
import struct
import zlib

from stt import Row, SttCore, SttProgram

NAME = "eth10_tx"
CLOCK_HZ = 40_000_000           # 4 clocks a bit, exactly
TDP_PIN, TDM_PIN = 0, 1         # uo_out[0] TD+, uo_out[1] TD-
TICK_HZ = 1000                  # timer tick: 1 ms
NLP_TICKS = 16                  # a link pulse every 16 ms
SCENARIOS = ["frame", "frame_last1", "link"]

# The frame: broadcast, from a locally administered address, EtherType
# 0x88B5 (IEEE 802 "local experimental"), a short message, padded to the
# 46-byte minimum payload.
DST = bytes([0xFF] * 6)
SRC = bytes([0x02, 0x48, 0x59, 0x44, 0x52, 0x41])        # 02:"HYDRA"
ETHERTYPE = 0x88B5
MESSAGE = b"Hello from Hydra: 10BASE-T from one 32-row state machine."
# A second frame whose very last bit is 1 (the first one's is 0): the end of
# a frame is where a stretched half-bit would hide, and which polarity the
# last half-bit has decides whether it can.
MESSAGE_ALT = b"Hello again from Hydra #8."


def message():
    sc = os.environ.get("STT_SCENARIO", SCENARIOS[0])
    return MESSAGE_ALT if sc == "frame_last1" else MESSAGE


def frame_bytes(message=MESSAGE):
    body = DST + SRC + struct.pack(">H", ETHERTYPE) + message
    body += bytes(max(0, 60 - len(body)))                   # pad to 64 with FCS
    fcs = struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)
    return bytes([0x55] * 7 + [0xD5]) + body + fcs


def program(clock_hz):
    prog = SttProgram([
        Row("START", "always", "NLP0",          act=["c2load"]),
        # Normal link pulse: positive for 4 clocks (100 ns), then idle.
        Row("NLP0",  "always", "NLP1",          pins={"pair": "d0"}),
        Row("NLP1",  "always", "NLP2"),
        Row("NLP2",  "always", "NLP3"),
        Row("NLP3",  "always", "NLP4"),
        Row("NLP4",  "always", "IW",            pins={"pair": "lo"}),
        # Idle: wait for the 1 ms tick in ONE row -- the tick lasts a single
        # clock, and a two-row loop would miss half of them.
        Row("IW",    "tmr",    "TICK",  "IW"),
        # On a tick: start a frame if the host has queued one...
        Row("TICK",  "fifo",   "F0",    "CNT",  act=["load", "cload"],
            pins={"pair": "sr"}),
        # ...otherwise count ticks toward the next link pulse.
        Row("CNT",   "always", "CZ",            act=["c2dec"]),
        Row("CZ",    "c2z",    "NLPGO", "IW"),
        Row("NLPGO", "always", "NLP0",          act=["c2load"]),
        # The bit engine, one row per clock, four clocks per bit. Bits 1-7
        # of a byte loop here (cnt counts them)...
        Row("F0",    "always", "B3",            act=["shift", "cdec"]),   # t1
        Row("B3",    "always", "B4",            pins={"pair": "tgl"}),    # t2
        Row("B4",    "cz",     "B8",    "B1"),                            # t3
        Row("B1",    "always", "F0",            pins={"pair": "sr"}),     # t0
        # ...and bit 8 is unrolled, so that its LAST row -- one that drives
        # no pin -- can ask whether another byte is queued. Asked any later,
        # on the row that should already be driving the next half-bit, a
        # "no" could not drive anything (pins change only when a row's test
        # passes) and the last half-bit would stretch by a clock.
        Row("B8",    "always", "B8A",           pins={"pair": "sr"}),     # t0
        Row("B8A",   "always", "B8B",           act=["shift"]),           # t1
        Row("B8B",   "always", "B8C",           pins={"pair": "tgl"}),    # t2
        Row("B8C",   "fifo",   "NB",    "EOF"),                           # t3
        # Next byte, at t0 of its first bit.
        Row("NB",    "always", "F0",            act=["load", "cload"],
            pins={"pair": "sr"}),
        # TP_IDL: positive for at least 250 ns, then idle.
        Row("EOF",   "always", "TW",            act=["cload_b"], pins={"pair": "d0"}),
        Row("TW",    "always", "TC",            act=["cdec"]),
        Row("TC",    "cz",     "TEND",  "TW"),
        # The next link pulse is a full 16 ms after the frame.
        Row("TEND",  "always", "IW",            act=["c2load"], pins={"pair": "lo"}),
    ])
    return prog


def build(clock_hz=CLOCK_HZ):
    if clock_hz != 40_000_000:
        raise SystemExit("eth10_tx needs a 40 MHz clock: 4 clocks a bit, exactly")
    scenario = os.environ.get("STT_SCENARIO", SCENARIOS[0])
    tick = clock_hz // TICK_HZ
    core = SttCore(program(clock_hz), slots=[("tdm", "pp"), ("tdp", "pp")],
                   period=tick, shift="right", fill="0",
                   cload=(7, 6, 0), c2load=NLP_TICKS, init_pins=[0, 0])
    frame = frame_bytes(message())
    if scenario.startswith("frame"):
        host, cycles = {0: list(frame)}, tick + len(frame) * 32 + 2000
    else:   # three link pulses, nothing to send
        host, cycles = {}, 2 * NLP_TICKS * tick + tick + 2000
    return dict(
        machines=[dict(core=core)],
        drive=[(0, 0, TDM_PIN), (0, 1, TDP_PIN)],
        host_bytes=host,
        watch={"tdp": TDP_PIN, "tdm": TDM_PIN},
        cycles=cycles,
    )


# ---- the far end: a 10BASE-T receiver, in nanoseconds ------------------------
def check(trace, clock_hz=CLOCK_HZ):
    scenario = os.environ.get("STT_SCENARIO", SCENARIOS[0])
    ns = 1e9 / clock_hz
    p, m = trace["tdp"], trace["tdm"]
    if any(a and b for a, b in zip(p, m)):
        return False, "TD+ and TD- both high at once"
    level = [a - b for a, b in zip(p, m)]                   # +1, -1 or 0
    # Runs of constant differential level: (start_ns, length_ns, level).
    runs, s = [], 0
    for t in range(1, len(level) + 1):
        if t == len(level) or level[t] != level[s]:
            runs.append((s * ns, (t - s) * ns, level[s]))
            s = t
    active = [r for r in runs if r[2] != 0]
    # Link pulses: an isolated positive run of 60-200 ns.
    nlps, frames, i = [], [], 0
    while i < len(active):
        st, ln, lv = active[i]
        if lv > 0 and 60 <= ln <= 200 and (i + 1 == len(active) or active[i + 1][0] > st + 1000):
            nlps.append((st, ln))
            i += 1
            continue
        # A frame: consecutive non-zero runs with no idle between them.
        j = i
        while j + 1 < len(active) and active[j + 1][0] == active[j][0] + active[j][1]:
            j += 1
        frames.append(active[i:j + 1])
        i = j + 1

    msgs = []
    if scenario == "link":
        if len(nlps) < 3 or frames:
            return False, f"expected 3 link pulses and no frames, saw {len(nlps)} and {len(frames)}"
        gaps = [(b[0] - a[0]) / 1e6 for a, b in zip(nlps, nlps[1:])]
        widths = sorted({round(w) for _, w in nlps})
        ok = all(8 <= g <= 24 for g in gaps)
        return ok, (f"{len(nlps)} link pulses, {widths} ns wide, "
                    f"{', '.join(f'{g:.3f}' for g in gaps)} ms apart (802.3: 8-24 ms)")

    if len(frames) != 1:
        return False, f"expected one frame, saw {len(frames)} (and {len(nlps)} link pulses)"
    f = frames[0]
    # Manchester decode: every bit has a transition at its middle; the value
    # is the level AFTER that transition. Sample at 1/4 and 3/4 of each bit.
    t0 = f[0][0]
    end = f[-1][0] + f[-1][1]
    def at(tns):
        for st, ln, lv in f:
            if st <= tns < st + ln:
                return lv
        return 0
    bits, t = [], t0
    while t + 100 <= end:
        a, b = at(t + 25), at(t + 75)
        if a == b:
            break                       # no mid-bit transition: end of data
        bits.append(1 if b > 0 else 0)
        t += 100
    tail = end - t                      # what follows the last bit
    data = bytes(sum(bits[k + i] << i for i in range(8)) for k in range(0, len(bits) - 7, 8))
    want = frame_bytes(message())
    if data[:8] != want[:8]:
        return False, f"preamble/SFD wrong: {data[:8].hex()}"
    body, fcs = data[8:-4], data[-4:]
    crc_ok = struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF) == fcs
    if data != want:
        return False, f"frame differs from what the host sent ({len(data)} bytes, CRC {'ok' if crc_ok else 'BAD'})"
    # TP_IDL: the last level must be positive and last 250 ns or more.
    last_pos = f[-1][2] > 0
    idl = f[-1][1] if last_pos else 0
    jitter = sorted({round(ln) for st, ln, lv in f[:-1]})
    ok = crc_ok and last_pos and idl >= 250 and set(jitter) <= {50, 100}
    return ok, (f"1 frame, {len(data)} bytes: preamble+SFD ok, CRC-32 "
                f"{'valid' if crc_ok else 'BAD'}, payload {body[14:14 + len(message())]!r}, "
                f"last bit {data[-1] >> 7}; "
                f"half-bit runs {jitter} ns; end-of-frame idle {idl:.0f} ns positive "
                f"(802.3: >= 250)")
