"""A protocol sniffer: five machines watch the same two wires and say what is on them.

Point the chip at a two-wire bus it has never seen: line 0 on ui_in[0], line 1
on ui_in[1]. Each machine is a detector for one protocol and raises its own
flag pin when its protocol's signature appears:

    uo_out[0]  UART at 230400 baud, on line 1
    uo_out[1]  UART at 460800 baud, on line 1
    uo_out[2]  UART at 921600 baud, on line 1
    uo_out[3]  I2C, line 0 = SCL, line 1 = SDA
    uo_out[4]  SPI mode 0, line 0 = SCK, line 1 = CS

The signatures, and what tells them apart:

  UART   a start bit low, eight data bits, a stop bit high, with every bit
         sampled at 1/4 and 3/4 and the two samples agreeing (UART changes
         only at bit boundaries) -- eight frames in a row at the candidate
         baud. A tighter version of isa_bench/detector.py; each machine
         accepts about +/-2.5% around its baud.
  I2C    a START (line 1 falls while line 0 is HIGH), then nine bits during
         each of which line 1 holds still while line 0 is high, the ninth
         low (a device acknowledged). An address nobody answers is not
         flagged.
  SPI    line 1 (CS) falls while line 0 (SCK) is LOW, after a CS-high
         period in which SCK never ticked; CS stays low, watched every other
         cycle, through whole bytes
         (eight rising edges each) and rises on a byte boundary with SCK low.

I2C's START and SPI's chip select are the same edge on line 1, with line 0 at
opposite levels, which is what separates the two. Each detector is one
program of 13 to 21 rows, and none of the five knows the others exist.

What it does not do: measure an unknown baud rate (each UART machine tests
one candidate), find which wire is which (the roles above are assumed), or
see SPI's data lines.

    python3 scripts/stt_build.py examples/sniffer.py --rtl

runs every scenario below on the model and the RTL; each must raise exactly
the expected flags.
"""
import os
import random
from bisect import bisect_right

from stt import Row, SttCore, SttProgram

NAME = "sniffer"
CLOCK_HZ = 50_000_000
BAUDS = [230_400, 460_800, 921_600]
FLAG = {"uart230k": 0, "uart460k": 1, "uart921k": 2, "i2c": 3, "spi": 4}
LINE0, LINE1 = 0, 1                       # ui_in pins
FRAMES_TO_CONFIRM = 8

# scenario -> the flags that must rise (and no others)
SCENARIOS = ["uart_230400", "uart_460800", "uart_921600", "uart_940000",
             "uart_903000", "uart_115200",
             "i2c_1mhz", "i2c_zeros", "spi_5mhz", "idle", "clock_only", "noise"]
EXPECT = {"uart_230400": {"uart230k"}, "uart_460800": {"uart460k"},
          "uart_921600": {"uart921k"}, "uart_115200": set(),
          "uart_940000": {"uart921k"}, "uart_903000": {"uart921k"},   # +/-2%
          "i2c_1mhz": {"i2c"}, "i2c_zeros": {"i2c"}, "spi_5mhz": {"spi"},
          "idle": set(), "clock_only": set(), "noise": set()}


def period(clock_hz, baud):
    x = clock_hz / baud
    p, f = int(x), round((x - int(x)) * 256)
    return (p + 1, 0) if f == 256 else (p, f)


# ---- the five detectors ------------------------------------------------------
def uart_detector(clock_hz, baud):
    """Every bit sampled twice, at 1/4 and 3/4 of the bit, and the two must
    agree: UART changes only at bit boundaries. The timer runs at half a
    bit; thalf at the falling edge puts its ticks on the quarter points.
    Eight such frames in a row, each with a start bit low and a stop bit
    high, raise the flag. Any failed check resets the count."""
    prog = SttProgram([
        Row("ARM",  "always", "IDLE",          act=["c2load"]),
        Row("IDLE", "in0l",   "Q1",   "IDLE",  act=["thalf"]),  # falling edge
        Row("Q1",   "tmr",    "S1",   "Q1"),
        Row("S1",   "in0l",   "Q2",   "BAD",   act=["cload"]),  # start, 1/4
        Row("Q2",   "tmr",    "S2",   "Q2"),
        Row("S2",   "in0l",   "A",    "BAD"),                   # start, 3/4
        Row("A",    "tmr",    "SA",   "A"),
        Row("SA",   "in0h",   "H",    "L"),                     # data, 1/4
        Row("H",    "tmr",    "HC",   "H",     act=["cdec"]),
        Row("HC",   "in0h",   "CNT",  "BAD"),                   # data, 3/4
        Row("L",    "tmr",    "LC",   "L",     act=["cdec"]),
        Row("LC",   "in0l",   "CNT",  "BAD"),
        Row("CNT",  "cz",     "STA",  "A"),
        Row("STA",  "tmr",    "STS",  "STA"),
        Row("STS",  "in0h",   "STB",  "BAD"),                   # stop, 1/4
        Row("STB",  "tmr",    "STC",  "STB"),
        Row("STC",  "in0h",   "GOOD", "BAD"),                   # stop, 3/4
        Row("GOOD", "always", "CHK",           act=["c2dec"]),
        Row("CHK",  "c2z",    "HIT",  "IDLE"),
        Row("HIT",  "always", "IDLE",          pins={0: "hi"}),
        Row("BAD",  "in0h",   "ARM",  "BAD"),
    ])
    p, f = period(clock_hz, 2 * baud)          # half a bit
    return SttCore(prog, slots=[("flag", "pp")], ins=["rx"], period=p,
                   period_frac=f, c2load=FRAMES_TO_CONFIRM, init_pins=[0])


def i2c_detector():
    """in0 = SCL, in1 = SDA. A START, then nine bits during each of which SDA
    holds still while SCL is high -- the rule every I2C data bit obeys, and
    random edges almost never do."""
    prog = SttProgram([
        Row("IDLE",  "in1h",   "ARMED"),                         # SDA high
        Row("ARMED", "in1l",   "START", "ARMED"),                # SDA falls...
        Row("START", "in0h",   "LOW",   "IDLE", act=["cload"]),  # ...while SCL high
        Row("LOW",   "in0l",   "RISE",  "LOW"),                  # SCL low
        Row("RISE",  "in0h",   "SAMP",  "RISE", act=["cdec"]),   # SCL rises
        Row("SAMP",  "in1h",   "H1",    "H0"),                   # SDA at the rise
        # SCL high: wait for it to fall, but give up if SDA moves meanwhile.
        Row("H1",    "in0l",   "CNT1",  "H1B"),
        Row("H1B",   "in1l",   "IDLE",  "H1"),
        Row("CNT1",  "cz",     "IDLE",  "RISE"),     # a high ninth bit: no ACK
        Row("H0",    "in0l",   "CNT",   "H0B"),
        Row("H0B",   "in1h",   "IDLE",  "H0"),
        Row("CNT",   "cz",     "HIT",   "RISE"),
        Row("HIT",   "always", "IDLE",          pins={0: "hi"}),
    ])
    return SttCore(prog, slots=[("flag", "pp")], ins=["scl", "sda"], period=1,
                   cload=(9, 0, 0), init_pins=[0])


def spi_detector():
    """in0 = SCK, in1 = CS (active low), mode 0: SCK idles low and never
    ticks while CS is high. I2C breaks that rule on every 1 bit (SCL pulses
    while SDA is high), so a CS-low period that follows clocking is ignored."""
    prog = SttProgram([
        Row("IDLE",  "in1h",   "ARMED"),                         # CS high
        Row("ARMED", "in1l",   "SEL",   "QUIET"),                # CS falls...
        Row("QUIET", "in0h",   "DISQ",  "ARMED"),                # SCK ticked: not SPI
        Row("DISQ",  "in1l",   "IDLE",  "DISQ"),                 # skip this one
        Row("SEL",   "in0l",   "RISE",  "IDLE", act=["cload"]),  # ...with SCK low
        # Through the byte, CS is watched every other cycle, not only at the
        # clock edges: it must not move until the byte is complete.
        Row("RISE",  "in0h",   "FALL",  "RISEC", act=["cdec"]),  # SCK rises
        Row("RISEC", "in1h",   "IDLE",  "RISE"),
        Row("FALL",  "in0l",   "CNT",   "FALLC"),                # SCK falls
        Row("FALLC", "in1h",   "IDLE",  "FALL"),
        Row("CNT",   "cz",     "END",   "RISE"),
        # A byte is done. Either CS rises now (a transfer of whole bytes) or
        # SCK rises again, which starts the next byte.
        Row("END",   "in1h",   "DESEL", "NEXT"),                 # CS rises...
        # cload_b loads 7: this rising edge is the next byte's first.
        Row("NEXT",  "in0h",   "FALL",  "END",  act=["cload_b"]),
        Row("DESEL", "in0l",   "HIT",   "IDLE"),                 # ...with SCK low
        Row("HIT",   "always", "IDLE",          pins={0: "hi"}),
    ])
    return SttCore(prog, slots=[("flag", "pp")], ins=["sck", "cs"], period=1,
                   cload=(8, 7, 0), init_pins=[0])


# ---- the worlds --------------------------------------------------------------
def _uart(clock_hz, baud, data, t0=200):
    bit, edges, k = clock_hz / baud, [], 0
    for b in data:
        for lvl in [0] + [(b >> i) & 1 for i in range(8)] + [1, 1]:
            edges.append((round(t0 + k * bit), LINE1, lvl))
            k += 1
    return edges, round(t0 + k * bit)


def _i2c(clock_hz, scl_hz, transfers, t0=200):
    """transfers: lists of bytes, each one START ... STOP. ACK from the far
    end is a low SDA in the ninth clock."""
    q = round(clock_hz / scl_hz / 4)            # quarter SCL period
    e, t = [], t0
    for bytes_ in transfers:
        e += [(t, LINE1, 0)]; t += 2 * q          # START: SDA falls, SCL high
        e += [(t, LINE0, 0)]; t += q
        for b in bytes_:
            for bit in [(b >> (7 - i)) & 1 for i in range(8)] + [0]:
                e += [(t, LINE1, bit)]; t += q    # SDA changes with SCL low
                e += [(t, LINE0, 1)]; t += 2 * q
                e += [(t, LINE0, 0)]; t += q
        e += [(t, LINE1, 0)]; t += q
        e += [(t, LINE0, 1)]; t += q              # STOP: SDA rises, SCL high
        e += [(t, LINE1, 1)]; t += 8 * q
    return e, t


def _spi(clock_hz, sck_hz, transfers, t0=200):
    h = round(clock_hz / sck_hz / 2)
    e, t = [(0, LINE1, 1), (0, LINE0, 0)], t0
    for bytes_ in transfers:
        e += [(t, LINE1, 0)]; t += h              # CS low, SCK low
        for _ in range(8 * len(bytes_)):
            e += [(t, LINE0, 1)]; t += h
            e += [(t, LINE0, 0)]; t += h
        e += [(t, LINE1, 1)]; t += 4 * h          # CS high, SCK low
    return e, t


def _world(scenario, clock_hz):
    rnd = random.Random(7)
    data = [rnd.randrange(256) for _ in range(12)]
    init = {LINE0: 1, LINE1: 1}                  # pulled up, as on a real bus
    if scenario.startswith("uart_"):
        edges, end = _uart(clock_hz, int(scenario[5:]), data)
    elif scenario == "i2c_1mhz":
        edges, end = _i2c(clock_hz, 1_000_000, [[0xA0, 0x12, 0x34], [0xA1, 0x5A]])
    elif scenario == "i2c_zeros":                # long SDA-low runs, SPI-shaped
        edges, end = _i2c(clock_hz, 1_000_000, [[0xA0, 0x00, 0x00, 0x80]])
    elif scenario == "spi_5mhz":
        init = {LINE0: 0, LINE1: 1}
        edges, end = _spi(clock_hz, 5_000_000, [[0x9F], [0x03, 0x00, 0x10]])
    elif scenario == "idle":
        edges, end = [], 4000
    elif scenario == "clock_only":               # a free-running clock on line 0
        h = round(clock_hz / 1_000_000 / 2)
        edges = [(t, LINE0, (t // h) & 1) for t in range(200, 6000, h)]
        end = 6000
    elif scenario == "noise":                    # both lines, random edges
        edges, t = [], 200
        while t < 20000:
            t += rnd.randrange(3, 120)
            edges.append((t, rnd.choice((LINE0, LINE1)), rnd.randrange(2)))
        end = 20000
    else:
        raise SystemExit(f"unknown scenario {scenario}")
    return init, sorted(edges), end


def build(clock_hz=CLOCK_HZ):
    scenario = os.environ.get("STT_SCENARIO", SCENARIOS[0])
    init, edges, end = _world(scenario, clock_hz)
    lines = {}
    for pin in (LINE0, LINE1):
        ts = [t for t, p, _ in edges if p == pin]
        vs = [v for _, p, v in edges if p == pin]
        lines[pin] = (ts, vs)

    def stimulus(t):
        out = {}
        for pin, (ts, vs) in lines.items():
            i = bisect_right(ts, t)
            out[pin] = vs[i - 1] if i else init[pin]
        return out

    machines = [dict(core=uart_detector(clock_hz, b)) for b in BAUDS]
    machines += [dict(core=i2c_detector()), dict(core=spi_detector())]
    read = [(k, 0, LINE1) for k in range(3)]                 # UART: line 1
    read += [(3, 0, LINE0), (3, 1, LINE1), (4, 0, LINE0), (4, 1, LINE1)]
    return dict(
        machines=machines,
        drive=[(k, 0, k) for k in range(5)],
        read=read,
        stimulus=stimulus,
        watch={name: pin for name, pin in FLAG.items()},
        cycles=end + 400,
    )


def check(trace, clock_hz=CLOCK_HZ):
    scenario = os.environ.get("STT_SCENARIO", SCENARIOS[0])
    raised = {name for name in FLAG if any(trace[name])}
    want = EXPECT[scenario]
    ok = raised == want
    return ok, (f"{scenario}: raised {sorted(raised) or 'nothing'}"
                + ("" if ok else f", expected {sorted(want) or 'nothing'}"))
