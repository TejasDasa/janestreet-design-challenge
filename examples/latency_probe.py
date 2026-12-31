"""A latency probe: how fast does a device answer, binned exactly to the clock.

Trading hardware lives or dies on response time, and the question a test
bench has to answer is rarely "what is the mean" -- it is "how many answers
missed the deadline, and by how much". This example asks it in hardware.

    machine 0      raises REQ (uo_out[0]), holds it, drops it, repeats.
    the device     answers by raising ACK some number of clocks after it
                   sees REQ, and drops ACK when REQ drops.
    machines 1-4   deadline monitors. Each sees REQ come back on ui_in[0]
                   (a jumper from uo_out[0] on the bench) and ACK on
                   ui_in[1]. On REQ's rising edge it resets its timer; when
                   the timer expires, T clocks later, it samples ACK once
                   and sets its flag (uo_out[1..4]) high if ACK was not yet
                   there.

With T = 20, 40, 80 and 160 clocks, the four flags sort every response into
one of five bins: < 20, 20-39, 40-79, 80-159, 160 or more. REQ and ACK pass
through the same input synchronizer, so the decision is exact: check() feeds
latencies two clocks either side of every deadline and requires every
monitor to switch exactly at its deadline, not a clock either side. Each monitor is 6 rows.

The flags say which bin the last response fell in. Counting them into a
histogram is left to whoever reads the pins: the host, the RP2040 on the
demo board, or a logic analyzer.

    python3 scripts/stt_build.py examples/latency_probe.py --rtl
"""
from stt import Row, SttCore, SttProgram

NAME = "latency_probe"
CLOCK_HZ = 50_000_000
DEADLINES = [20, 40, 80, 160]          # clocks, one per monitor
# A monitor flags late iff latency >= its timer period + 2: the two clocks
# are its own reaction (one row to see REQ, one to sample ACK), measured and
# identical for every monitor. The period is set 2 short to cancel them, so
# "late" means exactly "latency >= deadline".
OFFSET = 2
HOLD = 300                              # REQ high, then low, for this long
REQ_PIN, ECHO_PIN, ACK_PIN = 0, 0, 1    # uo_out[0]; ui_in[0], ui_in[1]
FLAG_PINS = [1, 2, 3, 4]
# Latencies the device under test will show, one per request: either side
# of every deadline, plus a fast and a very slow answer.
LATENCIES = [5] + [t + d for t in DEADLINES for d in (-2, -1, 0, 1, 2)] + [250]


def requester():
    prog = SttProgram([
        Row("REQ",  "always", "HIGH",         pins={0: "hi"}, act=["trst"]),
        Row("HIGH", "tmr",    "DROP", "HIGH"),
        Row("DROP", "always", "LOW",          pins={0: "lo"}),
        Row("LOW",  "tmr",    "REQ",  "LOW"),
    ])
    return SttCore(prog, slots=[("req", "pp")], period=HOLD, init_pins=[0])


def monitor(deadline):
    prog = SttProgram([
        Row("WLOW", "in0l",   "WREQ", "WLOW"),                # REQ low first
        Row("WREQ", "in0h",   "WAIT", "WREQ", act=["trst"]),  # REQ rises
        Row("WAIT", "tmr",    "SAMP", "WAIT"),                # T clocks later
        Row("SAMP", "in1h",   "OK",   "LATE"),                # ACK there?
        Row("OK",   "always", "WLOW",         pins={0: "lo"}),
        Row("LATE", "always", "WLOW",         pins={0: "hi"}),
    ])
    return SttCore(prog, slots=[("late", "pp")], ins=["req", "ack"],
                   period=deadline - OFFSET, init_pins=[0])


def build(clock_hz=CLOCK_HZ):
    lat = list(LATENCIES)
    state = dict(prev=0, due=None, k=0)

    def device(t, uo):
        """The device under test: ACK `lat[k]` clocks after it sees REQ
        rise, low again once REQ is low. Also the jumper: REQ back in."""
        req = uo >> REQ_PIN & 1
        if req and not state["prev"]:
            k = state["k"]
            state["due"] = t + (lat[k] if k < len(lat) else 10 ** 9)
            state["k"] = k + 1
        if not req:
            state["due"] = None
        state["prev"] = req
        ack = 1 if state["due"] is not None and t >= state["due"] else 0
        return {ECHO_PIN: req, ACK_PIN: ack}

    machines = [dict(core=requester())] + [dict(core=monitor(d)) for d in DEADLINES]
    read = []
    for k in range(1, 5):
        read += [(k, 0, ECHO_PIN), (k, 1, ACK_PIN)]
    return dict(
        machines=machines,
        drive=[(0, 0, REQ_PIN)] + [(k, 0, FLAG_PINS[k - 1]) for k in range(1, 5)],
        read=read,
        device=device,
        watch={"req": REQ_PIN, **{f"late{d}": p for d, p in zip(DEADLINES, FLAG_PINS)}},
        cycles=100 + 2 * HOLD * (len(lat) + 1),
    )


def check(trace, clock_hz=CLOCK_HZ):
    req = trace["req"]
    rises = [t for t in range(1, len(req)) if req[t] and not req[t - 1]]
    falls = [t for t in range(1, len(req)) if not req[t] and req[t - 1]]
    # Each monitor decides while REQ is high and holds its flag through the
    # low half; read every flag just before the next request.
    seen = []
    for k, f in enumerate(falls[:len(LATENCIES)]):
        when = f + HOLD // 2
        seen.append([trace[f"late{d}"][when] for d in DEADLINES])
    if len(seen) < len(LATENCIES):
        return False, f"only {len(seen)} of {len(LATENCIES)} requests completed"
    # Exactness: one offset c for every monitor, late iff L >= T + c.
    fits = []
    for c in range(-5, 6):
        want = [[int(L >= d + c) for d in DEADLINES] for L in LATENCIES]
        if want == seen:
            fits.append(c)
    bins = [sum(row) for row in seen]
    hist = [bins.count(b) for b in range(5)]
    edges = ["<20", "20-39", "40-79", "80-159", ">=160"]
    if fits != [0]:
        bad = [(L, row) for L, row in zip(LATENCIES, seen)]
        return False, f"the flags fit deadline offsets {fits}, not exactly 0: {bad}"
    return True, (f"{len(LATENCIES)} responses; every monitor flags late iff "
                  f"latency >= its deadline, exactly; histogram "
                  + ", ".join(f"{e}: {n}" for e, n in zip(edges, hist)))
