#!/usr/bin/env python3
"""Judge a logic-analyzer capture from the FPGA bench.

FPGA bring-up only. Reads a VCD (PulseView's File > Export > Value Change Dump:
compact, the recommended format for long captures), a CSV exported from
PulseView / sigrok (one row per sample, or with a time column), or one from
Saleae Logic 1.x/2.x (one row per change, with a time column), and runs one
of the checks below on the named channels. Each check prints what it measured and PASS or FAIL.

Channels are given as NAME=COLUMN, where COLUMN is the header name in the CSV
(D0, "Channel 0", ...) or a 0-based index among the data columns.

    bench_check.py uart    cap.csv rx=D3 --baud 9600 [--expect "FF EF 40 18"]
    bench_check.py spi     cap.csv cs=D2 sck=D1 mosi=D0 miso=D3 [--expect-miso ...]
    bench_check.py irig    cap.csv gen=D0 pps=D1 lock=D2
    bench_check.py eth     cap.csv tdp=D0 tdm=D1
    bench_check.py usb     cap.csv dp=D0 dm=D1
    bench_check.py sniffer cap.csv uart230k=D0 uart460k=D1 uart921k=D2 i2c=D3 spi=D4 --expect uart921k
    bench_check.py feeds   cap.csv a=D0 b=D1 --baud 1562500
    bench_check.py probe   cap.csv req=D0 late20=D1 late40=D2 late80=D3 late160=D4 ack=D6
    bench_check.py selftest            # checks the decoders on synthetic captures

At 24 MS/s a sample is 41.7 ns: enough for everything here except decoding
10BASE-T bits (a half-bit is 50 ns), which is why `eth` checks link pulses,
burst lengths and complementarity and leaves the frame to Wireshark.
"""
import argparse
import csv
import os
import struct
import sys
import zlib
from bisect import bisect_right

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "isa_bench"))
sys.path.insert(0, os.path.join(ROOT, "examples"))


# ---- reading captures --------------------------------------------------------
class Capture:
    """Edges per channel: a list of (time_s, level), the first entry the
    level at the start of the capture."""

    def __init__(self, names, edges, end):
        self.names, self.edges, self.end = names, edges, end

    def sig(self, col):
        if col in self.edges:
            return self.edges[col]
        try:
            return self.edges[self.names[int(col)]]
        except (ValueError, IndexError):
            raise SystemExit(f"no channel {col!r}; columns are {self.names}")

    @staticmethod
    def level(e, t):
        i = bisect_right([x for x, _ in e], t) - 1
        return e[max(i, 0)][1]


def read_csv(path, rate=None):
    rows, comments = [], []
    with open(path, newline="") as f:
        for line in f:
            if line.startswith(";"):
                comments.append(line)
            elif line.strip():
                rows.append(line)
    for c in comments:
        if "samplerate" in c.lower() and rate is None:
            v = c.split(":")[-1].strip().lower().replace(" ", "")
            mul = {"khz": 1e3, "mhz": 1e6, "ghz": 1e9, "hz": 1}
            for k in ("khz", "mhz", "ghz", "hz"):
                if v.endswith(k):
                    rate = float(v[:-len(k)]) * mul[k]
                    break
    reader = list(csv.reader(rows))
    header = [h.strip() for h in reader[0]]
    if all(_isnum(h) for h in header):                     # no header row
        header = [f"D{k}" for k in range(len(header))]
    else:
        reader = reader[1:]
    timecol = next((k for k, h in enumerate(header) if h.lower().startswith("time")), None)
    names = [h for k, h in enumerate(header) if k != timecol]
    edges = {n: [] for n in names}
    t = 0.0
    for k, r in enumerate(reader):
        if not r:
            continue
        if timecol is not None:
            t = float(r[timecol])
        elif rate:
            t = k / rate
        else:
            raise SystemExit("no time column and no samplerate: pass --rate")
        vals = [v for j, v in enumerate(r) if j != timecol]
        for n, v in zip(names, vals):
            lv = int(float(v)) & 1
            e = edges[n]
            if not e or e[-1][1] != lv:
                e.append((t, lv))
    # A change-only export (a time column, as Saleae writes) ends at the last
    # change, not where the capture ended; every signal holds its last level
    # after it. A per-sample export ends where it ends.
    end = t + 1.0 if timecol is not None and not rate else t
    return Capture(names, edges, end)


def read_vcd(path):
    """A VCD as PulseView/sigrok writes it: single-bit wires, changes only,
    an explicit timescale. The compact choice for long captures."""
    scale, ids, names, edges, t = 1e-12, {}, [], {}, 0.0
    units = {"s": 1, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}
    with open(path) as f:
        toks = f.read().split()
    i = 0
    while i < len(toks):
        tk = toks[i]
        if tk == "$timescale":
            j = toks.index("$end", i)
            spec = "".join(toks[i + 1:j])
            num = "".join(c for c in spec if c.isdigit()) or "1"
            scale = int(num) * units[spec[len(num):]]
            i = j
        elif tk == "$var":
            code, name = toks[i + 3], toks[i + 4]
            ids[code] = name
            names.append(name)
            edges[name] = []
            i = toks.index("$end", i)
        elif tk.startswith("#"):
            t = int(tk[1:]) * scale
        elif tk[0] in "01xXzZ" and tk[1:] in ids:
            e = edges[ids[tk[1:]]]
            lv = 1 if tk[0] == "1" else 0
            if not e or e[-1][1] != lv:
                e.append((t, lv))
        i += 1
    for n in names:
        if not edges[n] or edges[n][0][0] > 0:
            edges[n].insert(0, (0.0, edges[n][0][1] if edges[n] else 0))
    return Capture(names, edges, t)


def read_capture(path, rate=None):
    return read_vcd(path) if path.lower().endswith(".vcd") else read_csv(path, rate)


def _isnum(s):
    try:
        float(s)
        return True
    except ValueError:
        return False


def pulses(e, level=1):
    """(start, width) of every complete pulse at `level`."""
    out = []
    for (t0, v0), (t1, _) in zip(e, e[1:]):
        if v0 == level:
            out.append((t0, t1 - t0))
    return out[1:] if e and e[0][1] == level else out     # drop a cut-off first


def rises(e):
    return [t for (t, v), (_, pv) in zip(e[1:], e) if v and not pv]


# ---- checks ------------------------------------------------------------------
def uart_bytes(e, baud, end):
    bit, out, t = 1 / baud, [], None
    falls = [t for (t, v), (_, pv) in zip(e[1:], e) if not v and pv]
    nxt = 0.0
    for f in falls:
        if f < nxt:
            continue
        if f + 9.5 * bit > end:
            break
        bits = [Capture.level(e, f + (i + 0.5) * bit) for i in range(10)]
        if bits[0] == 0 and bits[9] == 1:
            out.append(sum(b << i for i, b in enumerate(bits[1:9])))
        nxt = f + 9.6 * bit
    return out


def check_uart(cap, ch, a):
    got = uart_bytes(cap.sig(ch["rx"]), a.baud, cap.end)
    text = " ".join(f"{b:02X}" for b in got)
    print(f"  {len(got)} bytes at {a.baud} baud: {text[:300]}")
    if a.expect:
        want = [int(x, 16) for x in a.expect.split()]
        hits = sum(got[i:i + len(want)] == want for i in range(len(got)))
        print(f"  expected sequence {a.expect!r} found {hits} time(s)")
        return hits > 0
    return bool(got)


def check_spi(cap, ch, a):
    cs, sck, mosi, miso = (cap.sig(ch[k]) for k in ("cs", "sck", "mosi", "miso"))
    lows = pulses(cs, 0)
    rs = rises(sck)
    tx = []
    for t0, w in lows:
        edges = [t for t in rs if t0 < t < t0 + w]
        mo = [Capture.level(mosi, t) for t in edges]
        mi = [Capture.level(miso, t) for t in edges]
        by = lambda bs: [sum(b << (7 - i) for i, b in enumerate(bs[k:k + 8])) for k in range(0, len(bs) - 7, 8)]
        tx.append((len(edges), by(mo), by(mi)))
    for n, mo, mi in tx[:5]:
        print(f"  CS low, {n} SCK rises: MOSI {' '.join(f'{b:02X}' for b in mo)}  "
              f"MISO {' '.join(f'{b:02X}' for b in mi)}")
    if rs:
        per = sorted(b - a_ for a_, b in zip(rs, rs[1:]))
        print(f"  SCK period {per[len(per) // 2] * 1e6:.2f} us; {len(tx)} transaction(s)")
    miso_lv = {v for _, v in miso}
    print(f"  MISO levels seen: {sorted(miso_lv)}"
          + ("  <- never changes: the flash is not driving it" if len(miso_lv) == 1 else ""))
    if a.expect_miso:
        want = [int(x, 16) for x in a.expect_miso.split()]
        return any(mi[:len(want)] == want for _, _, mi in tx)
    return bool(tx)


def check_irig(cap, ch, a):
    import irig_b
    gen, pps, lock = cap.sig(ch["gen"]), cap.sig(ch["pps"]), cap.sig(ch.get("lock", ch["pps"]))
    sym = []
    for t0, w in pulses(gen):
        ms = w * 1e3
        s = 0 if 1 < ms < 3.5 else 1 if 3.5 <= ms < 6.5 else "M" if 6.5 <= ms < 9 else "?"
        sym.append((t0, s))
    bad = [round(w * 1e3, 3) for _, w in pulses(gen) if not (1 < w * 1e3 < 9)]
    starts = [sym[i][0] for i in range(1, len(sym)) if sym[i][1] == "M" and sym[i - 1][1] == "M"]
    frames = []
    for st in starts:
        k = next(i for i, (t, _) in enumerate(sym) if t == st)
        if k + 100 <= len(sym):
            frames.append([s for _, s in sym[k:k + 100]])
    times = [irig_b.fmt(f) for f in frames]
    widths = sorted({round(w * 1e3, 2) for _, w in pulses(gen)})
    print(f"  {len(sym)} IRIG-B pulses, widths seen (ms): {widths[:6]}{' ...' if len(widths) > 6 else ''}; "
          f"{len(starts)} frame start(s); decoded {times}")
    pr = rises(pps)
    lat = []
    for st in starts:
        after = [p - st for p in pr if 0 <= p - st < 0.001]
        lat.append(after[0] if after else None)
    stray = [p for p in pr if not any(0 <= p - st < 0.001 for st in starts)]
    lk = rises(lock)
    print(f"  LOCK rose at {[round(t, 4) for t in lk]} s; PPS rises {len(pr)}, "
          f"latency after frame start (ns): {[round(l * 1e9) if l is not None else None for l in lat]}; "
          f"stray PPS: {len(stray)}")
    due = [l for st, l in zip(starts, lat) if lk and st > lk[0]]
    ok = (not bad and frames and all(l is not None for l in due) and due
          and max(due) - min(due) < 2.5 / 24e6 + 1e-9 and max(due) < 1e-6 and not stray)
    return ok


def check_eth(cap, ch, a):
    tdp, tdm = cap.sig(ch["tdp"]), cap.sig(ch["tdm"])
    both = [t for t, v in tdp if v and Capture.level(tdm, t)] + [t for t, v in tdm if v and Capture.level(tdp, t)]
    ps = pulses(tdp)
    # Bursts: groups of TD+ activity with gaps < 1 us.
    bursts, cur = [], None
    for t0, w in ps:
        if cur and t0 - (cur[0] + cur[1]) < 1e-6:
            cur[1] = t0 + w - cur[0]
        else:
            if cur:
                bursts.append(tuple(cur))
            cur = [t0, w]
    if cur:
        bursts.append(tuple(cur))
    nlp = [b for b in bursts if b[1] < 0.5e-6]
    frames = [b for b in bursts if b[1] >= 10e-6]
    gaps = [(b[0] - a_[0]) * 1e3 for a_, b in zip(nlp, nlp[1:])]
    print(f"  link pulses: {len(nlp)}, widths (ns) {sorted({round(w * 1e9) for _, w in nlp})[:5]}, "
          f"spacing (ms) {[round(g, 2) for g in gaps[:6]]}")
    print(f"  frame bursts: {len(frames)}, lengths (us) {[round(w * 1e6, 1) for _, w in frames[:5]]} "
          f"(an 83-byte frame is 66.4 us), every {[round(b[0] - a_[0], 3) for a_, b in zip(frames, frames[1:])][:4]} s")
    print(f"  TD+ and TD- both high: {len(both)} time(s)")
    print("  (24 MS/s cannot decode 50 ns half-bits: Wireshark is the check on the frame's content)")
    ok = (nlp and all(6 <= g <= 26 or g > 900 for g in gaps) and not both
          and (frames or not getattr(a, "frames", True)))
    return bool(ok)


def check_usb(cap, ch, a):
    import usb_ls
    dp, dm = cap.sig(ch["dp"]), cap.sig(ch["dm"])
    # Measure the bit: transitions sit on a k * bit grid; take the shortest run.
    tr = sorted({t for t, _ in dp[1:]} | {t for t, _ in dm[1:]})
    runs = [b - a_ for a_, b in zip(tr, tr[1:]) if b - a_ > 100e-9]
    bit = min(runs) if runs else 0
    pk, t = [], 0
    while True:
        ks = [x for x in tr if x > t and Capture.level(dp, x + 1e-9) and not Capture.level(dm, x + 1e-9)]
        if not ks:
            break
        t0 = ks[0]
        st = lambda x: ("SE0" if not Capture.level(dp, x) and not Capture.level(dm, x)
                        else "K" if Capture.level(dp, x) else "J")
        raw, prev, k = [], "J", 0
        while k < 80:
            s = st(t0 + (k + 0.5) / 1.5e6)
            if s == "SE0":
                break
            raw.append(1 if s == prev else 0)
            prev = s
            k += 1
        bits, ones = [], 0
        for b in raw:
            if ones == 6:
                ones = 0
                continue
            bits.append(b)
            ones = ones + 1 if b else 0
        if len(bits) >= 32:
            pid = sum(b << i for i, b in enumerate(bits[8:16]))
            fld = sum(b << i for i, b in enumerate(bits[16:27]))
            crc = sum(b << i for i, b in enumerate(bits[27:32]))
            pk.append((pid, fld, crc == usb_ls._crc5(bits[16:27])))
        t = t0 + (k + 3) / 1.5e6
    print(f"  shortest bit cell {bit * 1e9:.1f} ns (1.5 Mbit/s is 666.7 ns; one sample is 41.7 ns)")
    for pid, fld, ok in pk[:6]:
        print(f"  packet PID 0x{pid:02X} field 0x{fld:03X} CRC5 {'ok' if ok else 'BAD'}")
    return bool(pk) and all(ok for *_, ok in pk)


def check_sniffer(cap, ch, a):
    raised = [n for n in ch if n.startswith(("uart", "i2c", "spi")) and rises(cap.sig(ch[n]))]
    print(f"  flags that rose: {raised or 'none'}; expected {a.expect or 'none'}")
    return set(raised) == set((a.expect or "").split(",") if a.expect else [])


def check_feeds(cap, ch, a):
    fa = uart_frames(cap.sig(ch["a"]), a.baud, cap.end)
    fb = uart_frames(cap.sig(ch["b"]), a.baud, cap.end)
    n = min(len(fa), len(fb))
    skew = [(tb - ta) * 1e9 for (ta, _), (tb, _) in zip(fa[:n], fb[:n])]
    same = [x for (_, x), (_, y) in zip(fa[:n], fb[:n]) if x != y]
    print(f"  {len(fa)} frames on A, {len(fb)} on B; bytes differ {len(same)} time(s); "
          f"B after A (ns): min {min(skew):.0f}, max {max(skew):.0f}" if skew else "  no frames")
    return bool(skew) and not same and max(skew) - min(skew) <= 2 * 41.7 + 1


def uart_frames(e, baud, end):
    bit, out, nxt = 1 / baud, [], 0.0
    for (t, v), (_, pv) in zip(e[1:], e):
        if v or not pv or t < nxt or t + 9.5 * bit > end:
            continue
        bits = [Capture.level(e, t + (i + 0.5) * bit) for i in range(10)]
        if bits[0] == 0 and bits[9] == 1:
            out.append((t, sum(b << i for i, b in enumerate(bits[1:9]))))
        nxt = t + 9.6 * bit
    return out


def check_probe(cap, ch, a):
    import latency_probe as L
    req = cap.sig(ch["req"])
    ack = cap.sig(ch["ack"]) if "ack" in ch else [(0.0, 0)]
    clk = 1 / 15.625e6
    # A capture that opens with REQ already high opens mid-request: count it,
    # or every request after it is matched to the wrong latency. On the bench,
    # start recording and THEN press reset, so the first request is whole.
    rq = ([req[0][0]] if req and req[0][1] == 1 else []) + rises(req)
    ar = rises(ack)
    bad = 0
    for k, r in enumerate(rq[:len(L.LATENCIES)]):
        nxt = rq[k + 1] if k + 1 < len(rq) else cap.end
        lat_s = next((x - r for x in ar if r <= x < nxt), None)
        flags = [Capture.level(cap.sig(ch[f"late{d}"]), nxt - 1e-6) for d in L.DEADLINES]
        want = [int(L.LATENCIES[k] >= d) for d in L.DEADLINES]
        meas = f"{lat_s / clk:.1f}" if lat_s is not None else "none"
        flag = "" if flags == want else "   <- WRONG"
        bad += flags != want
        if k < 30:
            print(f"  request {k:2d}: responder set {L.LATENCIES[k]:3d} clocks, measured {meas:>6}; "
                  f"late flags {flags} expected {want}{flag}")
    return bool(rq) and bad == 0


# ---- self test: synthetic captures from the models ----------------------------
def selftest():
    import tempfile
    tmp = tempfile.mkdtemp()
    ok_all = True

    def write(path, chans, rate, n, fmt):
        with open(path, "w") as f:
            if fmt == "sigrok":
                f.write(f"; Samplerate: {rate / 1e6:g} MHz\n")
                f.write(",".join(f"D{k}" for k in range(len(chans))) + "\n")
                for i in range(n):
                    f.write(",".join(str(c(i / rate)) for c in chans) + "\n")
            else:
                f.write("Time[s], " + ", ".join(f"Channel {k}" for k in range(len(chans))) + "\n")
                last = None
                for i in range(n):
                    v = [c(i / rate) for c in chans]
                    if v != last:
                        f.write(f"{i / rate:.9f}, " + ", ".join(map(str, v)) + "\n")
                        last = v

    # UART at 9600: FF EF 40 18, in both formats.
    def uart_wave(data, baud, t0=0.001):
        def f(t):
            k = int((t - t0) * baud)
            if t < t0 or k >= len(data) * 11:
                return 1
            b, i = divmod(k, 11)
            return [0, *[(data[b] >> j) & 1 for j in range(8)], 1, 1][i]
        return f
    for fmt in ("sigrok", "saleae"):
        p = os.path.join(tmp, f"u_{fmt}.csv")
        write(p, [uart_wave([0xFF, 0xEF, 0x40, 0x18], 9600)], 24e6, int(24e6 * 0.006), fmt)
        cap = read_csv(p)
        a = argparse.Namespace(baud=9600, expect="FF EF 40 18")
        ok = check_uart(cap, {"rx": "0"}, a)
        print(f"selftest uart ({fmt}): {'PASS' if ok else 'FAIL'}")
        ok_all &= ok
    # IRIG-B from the example's own source, 3 s, with a PPS 192 ns after Pr.
    import irig_b
    edges, pr, times, frames, end = irig_b.world("lock", 1e6)
    ets = [t / 1e6 for t, _ in edges]
    evs = [v for _, v in edges]
    prs = [t / 1e6 for t, _ in pr]
    gen = lambda t: evs[bisect_right(ets, t) - 1] if bisect_right(ets, t) else 0
    pps = lambda t: int(any(p + 192e-9 <= t < p + 0.0045 for p in prs[1:]))
    lock = lambda t: int(t > prs[0] + 0.0075)
    p = os.path.join(tmp, "irig.csv")
    # Written as a change list with exact times, as a Saleae export is: PPS
    # 192 ns (3 clocks at 15.625 MHz) after each locked frame start.
    ev = sorted({*ets, *(x + 192e-9 for x in prs[1:]), *(x + 0.0045 for x in prs[1:]),
                 prs[0] + 0.0075})
    with open(p, "w") as f:
        f.write("Time[s], Channel 0, Channel 1, Channel 2\n0.0, 0, 0, 0\n")
        for x in ev:
            f.write(f"{x:.9f}, {gen(x + 1e-12)}, {pps(x + 1e-12)}, {lock(x + 1e-12)}\n")
    cap = read_csv(p)
    ok = check_irig(cap, {"gen": "0", "pps": "1", "lock": "2"}, None)
    print(f"selftest irig: {'PASS' if ok else 'FAIL'}")
    ok_all &= ok
    # The same capture as a VCD, in nanoseconds, as PulseView writes one.
    pv = os.path.join(tmp, "irig.vcd")
    with open(pv, "w") as f:
        f.write("$timescale 1 ns $end\n$scope module logic $end\n"
                "$var wire 1 ! D0 $end\n$var wire 1 \" D1 $end\n$var wire 1 # D2 $end\n"
                "$upscope $end\n$enddefinitions $end\n#0 0! 0\" 0#\n")
        last = (0, 0, 0)
        for x in ev:
            v = (gen(x + 1e-12), pps(x + 1e-12), lock(x + 1e-12))
            ch_ = "".join(f"{b}{c} " for b, c, p_ in zip(v, "!\"#", last) if b != p_)
            if ch_:
                f.write(f"#{round(x * 1e9)} {ch_}\n")
            last = v
    ok = check_irig(read_capture(pv), {"gen": "D0", "pps": "D1", "lock": "D2"}, None)
    print(f"selftest irig (vcd): {'PASS' if ok else 'FAIL'}")
    ok_all &= ok
    # The rest: captures made from the examples' own model runs, written as
    # change lists the way a Saleae export is.
    sys.path.insert(0, HERE)
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        import stt_build
        import gen_fpga_rom as G

    def model(name, clock, scenario=None, fpga=False):
        if fpga:
            mod = G.load_example_module(name, clock, scenario)
        else:
            mod = stt_build.load_example(os.path.join(ROOT, "examples", name + ".py"))
            if scenario:
                os.environ["STT_SCENARIO"] = scenario
        d = mod.build(int(clock))
        stt_build.make_image(d, int(clock))
        tr, _ = stt_build.simulate_model(d, d["cycles"])
        return tr

    def to_csv(path, tr, labels, clock):
        with open(path, "w") as f:
            f.write("Time[s], " + ", ".join(f"Channel {k}" for k in range(len(labels))) + "\n")
            last = None
            for i in range(len(tr[labels[0]])):
                v = [int(tr[l][i] or 0) for l in labels]
                if v != last:
                    f.write(f"{i / clock:.9f}, " + ", ".join(map(str, v)) + "\n")
                    last = v

    def run(name, check, labels, ch_names, clock, **kw):
        nonlocal ok_all
        p = os.path.join(tmp, name + ".csv")
        to_csv(p, kw.pop("trace"), labels, clock)
        cap = read_csv(p)
        ch = {n: str(k) for k, n in enumerate(ch_names)}
        ok = check(cap, ch, argparse.Namespace(**kw))
        print(f"selftest {name}: {'PASS' if ok else 'FAIL'}")
        ok_all &= bool(ok)

    run("usb", check_usb, ["dp", "dm"], ["dp", "dm"], 45e6,
        trace=model("usb_ls", 45e6, "in_all_ones"))
    run("eth_frame", check_eth, ["tdp", "tdm"], ["tdp", "tdm"], 40e6,
        trace=model("eth10_tx", 40e6, "frame"))
    run("eth_link", check_eth, ["tdp", "tdm"], ["tdp", "tdm"], 40e6,
        trace=model("eth10_tx", 40e6, "link"), frames=False)
    run("feeds", check_feeds, ["a", "b"], ["a", "b"], 15.625e6,
        trace=model("ab_feeds", 15.625e6, fpga=True), baud=1562500)
    run("probe", check_probe, ["req", "late20", "late40", "late80", "late160"],
        ["req", "late20", "late40", "late80", "late160"], 15.625e6,
        trace=model("latency_probe", 15.625e6, fpga=True))
    run("sniffer", check_sniffer, ["uart230k", "uart460k", "uart921k", "i2c", "spi"],
        ["uart230k", "uart460k", "uart921k", "i2c", "spi"], 15.625e6,
        trace=model("sniffer", 15.625e6, "uart_921600", fpga=True), expect="uart921k")
    # SPI: a JEDEC ID read, mode 0, 250 kHz SCK, flash answering EF 40 18.
    mo, mi = [0x9F, 0, 0, 0], [0xFF, 0xEF, 0x40, 0x18]
    half, t0 = 2e-6, 10e-6
    with open(os.path.join(tmp, "spi.csv"), "w") as f:
        f.write("Time[s], Channel 0, Channel 1, Channel 2, Channel 3\n0.0, 1, 0, 0, 1\n")
        for k in range(32):
            b_o = (mo[k // 8] >> (7 - k % 8)) & 1
            b_i = (mi[k // 8] >> (7 - k % 8)) & 1
            t = t0 + k * 2 * half
            f.write(f"{t:.9f}, 0, 0, {b_o}, {b_i}\n{t + half:.9f}, 0, 1, {b_o}, {b_i}\n")
        f.write(f"{t0 + 64 * half:.9f}, 0, 0, 0, 1\n{t0 + 66 * half:.9f}, 1, 0, 0, 1\n")
    ok = check_spi(read_csv(os.path.join(tmp, "spi.csv")), {"cs": "0", "sck": "1", "mosi": "2", "miso": "3"},
                   argparse.Namespace(expect_miso="FF EF 40 18"))
    print(f"selftest spi: {'PASS' if ok else 'FAIL'}")
    ok_all &= ok
    print("OK" if ok_all else "FAIL")
    return 0 if ok_all else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n\n", 2)[2])
    ap.add_argument("check", choices=["uart", "spi", "irig", "eth", "usb", "sniffer",
                                      "feeds", "probe", "selftest"])
    ap.add_argument("csv", nargs="?")
    ap.add_argument("channels", nargs="*", help="NAME=COLUMN")
    ap.add_argument("--rate", type=float, default=None, help="samples/s if the CSV has no time column or rate comment")
    ap.add_argument("--baud", type=float, default=9600)
    ap.add_argument("--expect", default=None)
    ap.add_argument("--expect-miso", default=None)
    ap.add_argument("--no-frames", dest="frames", action="store_false",
                    help="eth: a capture of idle link pulses only")
    a = ap.parse_args()
    if a.check == "selftest":
        return selftest()
    cap = read_capture(a.csv, a.rate)
    ch = dict(c.split("=", 1) for c in a.channels)
    ok = globals()[f"check_{a.check}"](cap, ch, a)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
