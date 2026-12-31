"""A/B market-data feeds: two lines, same bytes, an exact skew between them.

Exchanges publish the same market data on two independent lines, A and B, and
a feed handler has to arbitrate: take each message from whichever line
delivers it first, and not be fooled when one line lags. Testing a handler
needs both lines, with a known and repeatable skew. This is that generator.

    machine 0, feed A on uo_out[0]: UART frames in bursts -- BURST frames
        back to back, then GAP bit-times of silence -- carrying the host's
        bytes. Every byte it sends, it also pushes down the link (SPEC 9.1).
    machine 1, feed B on uo_out[1]: the same program, fed by the link
        instead of the host, with SKEW bit-times of delay at the start of
        each burst.

Both machines run identical rows apart from the push; they differ only in
configuration (delay, and gap, which B leaves to A),
so a B frame starts a fixed number of clocks after its A frame, every frame,
every burst. Timing is exact to the clock because nothing in a machine can
stall: check() measures every frame edge on both lines and requires the
skew, the spacing inside a burst and the gap between bursts each to be one
single value.

ui_in[2] is GO: nothing is sent until it is high. On the demo board the RP
fills feed A's FIFO (4 bytes) by hand-clocking, raises GO, and starts the
full-speed clock, which sends one burst at line rate. Streaming more needs
the RP2040 PIO host described in docs/new-protocol.md.

    python3 scripts/stt_build.py examples/ab_feeds.py --rtl
"""
from stt import Row, SttCore, SttProgram

NAME = "ab_feeds"
CLOCK_HZ = 50_000_000
BAUD = 5_000_000            # 10 clocks a bit at 50 MHz, 9 at 45 MHz
BURST = 4                   # frames per burst
GAP = 20                    # bit-times of silence between bursts
SKEW = 3                    # feed B's delay, in bit-times
A_PIN, B_PIN, GO_PIN = 0, 1, 2
# Sequence-numbered "messages": the low byte of a sequence number.
DATA = [0x10 + i for i in range(12)]
GO_AT = 100


def feed(period, push, delay, gap):
    """One feed. `push` forwards each byte down the link; `delay` is the
    burst-start delay in bit-times (cload_b); `gap` the silence after a
    burst (cload_c).

    Feed B's gap is 0: it must be idle again before A starts the next burst,
    so that its delay is counted from A's first byte arriving, not from the
    end of its own gap. B's silence between bursts comes from A's."""
    # push shares an action group with load, so it gets a row of its own.
    # Feed B has the same row with nothing in it, which keeps the two feeds'
    # timing identical.
    fwd = ["push"] if push else []
    prog = SttProgram([
        Row("ARM",   "in1h",   "IDLE",  "ARM",  act=["c2load"]),       # GO
        Row("IDLE",  "fifo",   "FWD",   "IDLE", act=["load", "cload_b", "trst"]),
        Row("FWD",   "always", "DLY0",          act=fwd),
        Row("DLY0",  "cz",     "GO",    "DLY"),
        Row("DLY",   "tmr",    "DLY0",  "DLY",  act=["cdec"]),
        Row("GO",    "always", "START",         pins={0: "lo"}, act=["cload", "trst"]),
        Row("START", "tmr",    "DATA",  "START", pins={0: "sr"}),
        Row("DATA",  "tmr",    "CHECK", "DATA",  pins={0: "sr"}, act=["shift", "cdec"]),
        Row("CHECK", "cz",     "STOP",  "DATA"),
        Row("STOP",  "tmr",    "BURST", "STOP", act=["c2dec"]),
        Row("BURST", "c2z",    "GAP",   "NEXT"),
        # Next frame of the burst: straight away, the byte is already here.
        Row("NEXT",  "fifo",   "FWD2",  "NEXT", pins={0: "lo"},
            act=["load", "cload", "trst"]),
        Row("FWD2",  "always", "START",         act=fwd),
        Row("GAP",   "always", "GAPC",          act=["cload_c"]),
        Row("GAPC",  "cz",     "ARM",   "GAPW"),             # test, then wait
        Row("GAPW",  "tmr",    "GAPC",  "GAPW", act=["cdec"]),
    ])
    return SttCore(prog, slots=[("tx", "pp")], ins=["go", "go"], period=period,
                   shift="right", fill="1", cload=(8, delay, gap),
                   c2load=BURST, init_pins=[1])


def build(clock_hz=CLOCK_HZ):
    bit = clock_hz / BAUD
    if bit != int(bit):
        raise SystemExit(f"{clock_hz} Hz is not a whole number of clocks per bit at {BAUD} baud")
    bit = int(bit)
    a = feed(bit, push=True, delay=0, gap=GAP)
    b = feed(bit, push=False, delay=SKEW, gap=0)

    def stimulus(t):
        return {GO_PIN: 1 if t >= GO_AT else 0}

    frames = len(DATA)
    bursts = -(-frames // BURST)
    cycles = GO_AT + 200 + bit * (frames * 11 + bursts * (GAP + SKEW + 4))
    return dict(
        machines=[dict(core=a, link_in=0), dict(core=b, link_in=1)],
        drive=[(0, 0, A_PIN), (1, 0, B_PIN)],
        read=[(0, 0, GO_PIN), (0, 1, GO_PIN), (1, 0, GO_PIN), (1, 1, GO_PIN)],
        stimulus=stimulus,
        host_bytes={0: DATA},
        watch={"a": A_PIN, "b": B_PIN},
        cycles=cycles,
    )


def frames(line, bit):
    """(start clock, byte) for every 8N1 frame on a recorded line."""
    out, t = [], 1
    while t < len(line):
        if line[t - 1] == 1 and line[t] == 0:
            mids = [t + int((i + 0.5) * bit) for i in range(10)]
            if mids[-1] >= len(line):
                break
            bits = [line[m] for m in mids]
            if bits[0] == 0 and bits[9] == 1:
                out.append((t, sum(v << i for i, v in enumerate(bits[1:9]))))
            t = mids[-1]
        t += 1
    return out


def check(trace, clock_hz=CLOCK_HZ):
    bit = int(clock_hz / BAUD)
    fa, fb = frames(trace["a"], bit), frames(trace["b"], bit)
    da, db = [v for _, v in fa], [v for _, v in fb]
    if da != DATA or db != DATA:
        return False, f"A carried {[hex(v) for v in da]}, B {[hex(v) for v in db]}"
    skews = {tb - ta for (ta, _), (tb, _) in zip(fa, fb)}
    starts = [t for t, _ in fa]
    steps = [y - x for x, y in zip(starts, starts[1:])]
    inside = {s for i, s in enumerate(steps) if (i + 1) % BURST}
    between = {s for i, s in enumerate(steps) if not (i + 1) % BURST}
    ok = len(skews) == 1 and len(inside) == 1 and len(between) == 1
    lag = (f"B trails A by {next(iter(skews))} clocks on every frame"
           if len(skews) == 1 else f"B's lag VARIES: {sorted(skews)} clocks")
    msg = (f"{len(fa)} frames on each feed, bytes identical; {lag} "
           f"(SKEW {SKEW} bit-times = {SKEW * bit}); "
           f"frame spacing in a burst {sorted(inside)}, burst to burst "
           f"{sorted(between)} clocks")
    return ok, msg
