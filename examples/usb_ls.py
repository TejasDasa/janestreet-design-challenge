"""USB low-speed: a token packet sent by one machine and received by another.

Machine 0 runs the reference USB low-speed transmitter (isa_bench/programs.py,
stt_usb_1pin): it takes a PID and an 11-bit address/endpoint field from the
host and sends a complete token packet -- SYNC, PID, field, CRC5 computed
on-chip, bit stuffing after six ones, NRZI on the D+/D- pair, and an
end-of-packet of two bit times of SE0 then J.

Machine 1 runs the reference receiver (stt_usb_rx). NRZI decoding needs the
previous bit, which no instruction can compare against, so the receiver drives
each decoded bit on a uio pin and reads it back (docs/usb-rx-analysis.md).
It un-stuffs, and pushes the packet's four bytes to the host.

Everything is on-chip: D+ goes out on uio[0] (pin 8) and comes straight back
in through the same pad to machine 1; the decoded-bit loopback is uio[2]
(pin 10). D+ and D- are also copied to uo_out[0] and uo_out[1] for a probe.

At 45 MHz a low-speed bit (1.5 Mbit/s) is exactly 30 clocks.

check() decodes the wire the way a USB host's receiver would -- line states,
NRZI, un-stuffing, SYNC, the PID's check nibble, CRC5 (its own
implementation, checked against the USB CRC whitepaper's vectors), SE0 --
measures every transition against the bit grid, and compares what machine 1
received.

    python3 scripts/stt_build.py examples/usb_ls.py --rtl
"""
import os

import programs as P

NAME = "usb_ls"
CLOCK_HZ = 45_000_000
BIT_HZ = 1_500_000
DP_OUT, DM_OUT = 0, 1           # uo_out copies for a probe
DP_PAD, DM_PAD, DEC_PAD = 8, 9, 10
# One token per scenario: the receiver finds the end of a packet by the line
# going idle, so packets need gaps, and a host writes a whole packet at once.
PACKETS = {
    "setup_addr0": (0x2D, 0x000),                    # SETUP, address 0, endpoint 0
    "out_3a_ep10": (0xE1, 0x3A | (0xA << 7)),        # OUT
    "in_all_ones": (0x69, 0x7FF),                    # IN, forces bit stuffing
    "in_addr1":    (0x69, 0x001),
}
SCENARIOS = list(PACKETS)


def _crc5(bits):
    """USB CRC5, written here from the definition: x^5 + x^2 + 1, register
    preset to ones, data LSB first, result complemented."""
    reg = 0x1F
    for b in bits:
        fb = (reg >> 4) ^ b
        reg = ((reg << 1) & 0x1F) ^ (0x05 if fb else 0)
    reg ^= 0x1F
    return int(format(reg, "05b")[::-1], 2)          # as sent, LSB first


def _field_bits(field):
    return [(field >> i) & 1 for i in range(11)]


# The USB CRC whitepaper's worked examples, so the checker is right on its own.
for _a, _e, _want in ((0x15, 0xE, 0b11101), (0x3A, 0xA, 0b00111), (0x70, 0x4, 0b01110)):
    assert _crc5(_field_bits(_a | (_e << 7))) == _want, "CRC5 self-test"


def _period(clock_hz):
    x = clock_hz / BIT_HZ
    p, f = int(x), round((x - int(x)) * 256)
    return (p + 1, 0) if f == 256 else (p, f)


def build(clock_hz=CLOCK_HZ):
    scenario = os.environ.get("STT_SCENARIO", SCENARIOS[0])
    pid, field = PACKETS[scenario]
    p, f = _period(clock_hz)
    tx, _ = P.stt_usb_1pin(p)
    rx, _ = P.stt_usb_rx(p)
    tx.F = rx.F = f
    return dict(
        machines=[dict(core=tx), dict(core=rx)],
        drive=[(0, 0, DP_PAD), (0, 1, DM_PAD), (0, 0, DP_OUT), (0, 1, DM_OUT),
               (1, 0, DEC_PAD)],
        read=[(1, 0, DEC_PAD), (1, 1, DP_PAD), (0, 0, DEC_PAD), (0, 1, DP_PAD)],
        host_bytes={0: [pid, field & 0xFF, field >> 8]},
        host_read={1: 4},
        watch={"dp": DP_OUT, "dm": DM_OUT},
        cycles=int(70 * clock_hz / BIT_HZ) + 600,
    )


# ---- the far end: a USB low-speed receiver -----------------------------------
def check(trace, clock_hz=CLOCK_HZ):
    scenario = os.environ.get("STT_SCENARIO", SCENARIOS[0])
    pid, field = PACKETS[scenario]
    bit = clock_hz / BIT_HZ
    dp, dm = trace["dp"], trace["dm"]
    # Low speed: J is D- high, K is D+ high, SE0 both low.
    state = ["SE0" if not a and not b else "K" if a and not b else "J" if b and not a else "SE1"
             for a, b in zip(dp, dm)]
    if "SE1" in state:
        return False, f"D+ and D- both high at clock {state.index('SE1')}"
    try:
        t0 = state.index("K")                          # first bit of SYNC
    except ValueError:
        return False, "no packet on the wire"
    # Every transition must sit on the bit grid t0 + k * bit.
    edges = [t for t in range(t0 + 1, len(state)) if state[t] != state[t - 1]]
    worst = max((abs((t - t0) - round((t - t0) / bit) * bit) for t in edges), default=0)
    # Sample mid-bit: NRZI (no change = 1), un-stuff, stop at SE0.
    raw, prev, k = [], "J", 0
    while True:
        s = int(t0 + (k + 0.5) * bit)
        if s >= len(state):
            return False, "packet never ended (no SE0)"
        if state[s] == "SE0":
            break
        raw.append(1 if state[s] == prev else 0)
        prev = state[s]
        k += 1
    se0 = [int(t0 + (k + j + 0.5) * bit) for j in range(3)]
    eop_ok = (se0[2] < len(state) and state[se0[0]] == "SE0"
              and state[se0[1]] == "SE0" and state[se0[2]] == "J")
    bits, ones, stuffed = [], 0, 0
    for b in raw:
        if ones == 6:
            if b != 0:
                return False, "stuffing error: seven ones in a row"
            ones, stuffed = 0, stuffed + 1
            continue
        bits.append(b)
        ones = ones + 1 if b else 0
    if len(bits) != 32:
        return False, f"{len(bits)} bits after un-stuffing, a token is 32"
    sync = sum(b << i for i, b in enumerate(bits[0:8]))
    got_pid = sum(b << i for i, b in enumerate(bits[8:16]))
    got_field = sum(b << i for i, b in enumerate(bits[16:27]))
    crc_ok = _crc5(bits[16:27]) == sum(b << i for i, b in enumerate(bits[27:32]))
    pid_ok = (got_pid & 0xF) == (~got_pid >> 4) & 0xF
    wire_ok = (sync == 0x80 and got_pid == pid and got_field == field
               and pid_ok and crc_ok and eop_ok and worst <= 1.0 + 1e-6)
    # (Within one clock of the grid: 0 when a bit is a whole number of clocks,
    # as at 45 MHz; at most 1 with the fractional timer, as at 50 MHz.)
    # What machine 1 decoded: SYNC, PID, the field and CRC5 as bytes.
    want_rx = [0x80, pid, field & 0xFF, ((field >> 8) & 7) | (_crc5(_field_bits(field)) << 3)]
    rx = trace.get("host_rx", {}).get(1) or trace.get("host_rx", {}).get("1") or []
    rx_ok = list(rx)[:4] == want_rx
    msg = (f"{scenario}: wire PID 0x{got_pid:02X} field 0x{got_field:03X}, SYNC "
           f"{'ok' if sync == 0x80 else hex(sync)}, PID check {'ok' if pid_ok else 'BAD'}, "
           f"CRC5 {'ok' if crc_ok else 'BAD'}, {stuffed} stuffed bit(s), EOP "
           f"{'SE0 SE0 J' if eop_ok else 'BAD'}, worst edge {worst:.2f} clocks off "
           f"the grid; machine 1 received {[hex(v) for v in rx]}"
           + ("" if rx_ok else f", expected {[hex(v) for v in want_rx]}"))
    return wire_ok and rx_ok, msg
