"""Generate the FPGA loader's bit stream from the Python encoder.

FPGA BRING-UP INFRASTRUCTURE. Not part of the ASIC submission: nothing here
is taped out, and `rtl2/stt_loader.v` exists so a Zynq can bring the design
up with no host attached.

Everything this emits comes from the same objects the benchmarks use --
`SttProgram`, `SttCore`, `PinPlan`, `Format(...).encode`, `config_word` --
because a hand-copied stream that disagrees with the encoder by one bit is
the failure this project has already paid for twice (docs/writeup.md 4.3).

    python3 scripts/gen_fpga_rom.py --div 8 --nsm 1 -o rtl2/stt_rom.vh

The first program is a pin toggle, not a protocol: the simplest thing that
proves the loader, the imem write path, the machine and the pin path all
work at once. If the LED blinks, all four are good.

The LED is driven from slot 1, not slot 0, and that is deliberate. An output
select field holds the driver index directly, and those fields RESET to zero
-- so a pin fed by slot 0 (driver 0) would blink even if the pin-assignment
chain had never shifted a single bit. Slot 1 is driver 1, a value the chain
has to carry, so the blink distinguishes "chain loaded" from "chain matched
its reset value". The other fifteen pins keep select 0 and sit at whatever
slot 0 was initialised to, which this program never writes.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "isa_bench"))
sys.path.insert(0, os.path.join(ROOT, "rtl2", "tb"))

from lockstep import CFG_BITS, config_word          # noqa: E402
from pinmap import PinPlan                          # noqa: E402
from devices import crc5_usb, bits_lsb              # noqa: E402
from rowformat import Format                        # noqa: E402
from stt import Row, SttCore, SttProgram            # noqa: E402
import programs as P_REF                            # noqa: E402

STT_ROWS = 32
ROW_W = 32
TIMER_MAX = 0xFFFF       # cfg_period is 16 bits (SPEC section 2)


def blink_program():
    """Toggle slot 1 once every CLOAD timer periods.

    The timer alone cannot reach human time: P is 16 bits, so at 15.625 MHz a
    full period is 4.2 ms. Counter 1 supplies the rest of the ratio -- one
    decrement per timer tick, toggle when it reaches zero.

    Five rows, and the loop is exactly P cycles per iteration: TICK waits for
    the tick, DEC and CHK cost two cycles, and the timer free-runs through
    them so the next tick lands P-2 cycles later.
    """
    return SttProgram([
        Row("INIT",   "always", "TICK",              act=["cload", "trst"]),
        Row("TICK",   "tmr",    "DEC",   f="TICK"),
        Row("DEC",    "always", "CHK",               act=["cdec"]),
        Row("CHK",    "cz",     "TOGGLE", f="TICK"),
        Row("TOGGLE", "always", "TICK",   pins={1: "tgl"}, act=["cload"]),
    ])


def uart_tx_program(period, byte):
    """The isa_bench UART TX reference, with its byte source changed.

    RETURNS (program, reference_core). The timing rows -- START, DATA, CHECK
    and STOP, which are what actually make a UART frame -- are copied from
    `programs.stt_uart_tx` untouched. Only the IDLE row changes, and it has to:

        reference   Row("IDLE", "fifo", "START", pins={0:"lo"},
                                 act=["load", "cload", "trst"])
        here        Row("IDLE", "tmr",  "START", pins={0:"lo"},
                                 act=["loadk", "cload", "trst"])

    The reference is a HOST-FED transmitter. `fifo` tests the TX FIFO and
    `load` pops a byte from it, so with no host attached `fifo` is permanently
    false and the machine sits in IDLE forever without sending anything. The
    pin plan cannot fix that -- it is not a pin assignment problem -- so the
    byte source moves to `loadk`, which loads the configured constant K. Both
    are first-class actions in SPEC section 6.

    The gate becomes `tmr` rather than `always`, and that is not cosmetic.
    With `always` the next frame starts the cycle after the stop bit ends, and
    for 0x55 -- which alternates -- the line becomes an unbroken square wave:
    every frame is start,1,0,1,0,1,0,1,0,stop = 0101010101, so the whole
    stream is periodic with a period of two bit times and NO frame boundary
    exists to find. A receiver still decodes 0x55 from any phase, but nothing
    can verify the framing, in simulation or on a scope. `tmr` holds IDLE for
    one more bit period, so each frame is start + 8 data + stop + one idle
    bit, the line is high for two consecutive bit times between frames, and
    the boundary is unambiguous.
    """
    _ref_core, ref = P_REF.STT_1PIN["uart_tx"](period)
    rows = []
    for r in ref.rows:
        test, act = r.test, list(r.act)
        if r.name == "IDLE":
            test = "tmr"
            act = ["loadk" if a == "load" else a for a in act]
        rows.append(Row(r.name, test, r.t, f=r.f, pins=dict(r.pins), act=act))
    return SttProgram(rows), _ref_core


def baud_period(f_sys_hz, baud):
    """(P, achieved baud, error fraction). P is an integer number of cycles,
    so the achieved rate is rarely exactly the requested one."""
    p = max(1, round(f_sys_hz / baud))
    got = f_sys_hz / p
    return p, got, (got - baud) / baud


def baud_period_frac(f_sys_hz, baud):
    """(P, F, achieved baud, error fraction) for SPEC 8.4.1's fractional
    period: the mean bit is P + F/256 cycles, so the error is the rounding of
    F to 1/256 of a cycle rather than of P to a whole one."""
    x = f_sys_hz / baud
    p = int(x)
    f = round((x - p) * 256)
    if f == 256:
        p, f = p + 1, 0
    got = f_sys_hz / (p + f / 256)
    return p, f, got, (got - baud) / baud


def toggle_divisor(f_sys_hz, seconds, period):

    """How many timer ticks make one toggle take `seconds`."""
    n = round(seconds * f_sys_hz / period)
    return max(1, min(255, n))       # counter 1 is 8 bits (SPEC section 2)


# Loopback pin assignment. TX must be a uo_out pin and RX must read a uio pin,
# because the iomux's input map is pin_val = {uio_in, ui_in}: pin index p < 8
# reads ui_in[p], NOT uo_out[p]. uo_out and ui_in are different physical pins
# that happen to share an index, so a machine CANNOT read back a uo_out pin and
# the loop has to leave the chip and come back on uio.
LB_TX_PIN    = 0    # uo_out[0], Pmod JA pin 1
LB_RX_PIN    = 8    # uio[0],    Pmod JB pin 1
LB_DOUT_PIN  = 1    # uo_out[1], Pmod JA pin 2 -- host port data out
LB_STB_PIN   = 7    # ui_in[7]  -- host port strobe
LB_DIN_PIN   = 6    # ui_in[6]  -- host port data in

# USB loopback. The transmitter's pair writes two slots at once, so D+ and D-
# take two pins; only D+ is looped back, because the receiver has two inputs
# and the second is spent on the decoded-bit loopback NRZI needs.
UB_DP_PIN    = 0    # uo_out[0], JA1 -- D+, the loop source
UB_DM_PIN    = 1    # uo_out[1], JA2 -- D-, observable but not looped
UB_DOUT_PIN  = 2    # uo_out[2], JA3 -- host port data out
UB_ARRIVE    = 8    # uio[0],    JB1 -- where D+ comes back
UB_DEC_PIN   = 9    # uio[1],    JB2 -- the decoded-bit loopback

# SPI flash. CS, SCK and MOSI are outputs; MISO has to arrive on a uio pin,
# because a machine cannot read back a uo_out pin -- the iomux input map is
# {uio_in, ui_in}, so index p < 8 reads ui_in[p], a different physical pin.
SF_MOSI_PIN  = 0    # uo_out[0], JA1 -> flash DI
SF_SCK_PIN   = 1    # uo_out[1], JA2 -> flash CLK
SF_CS_PIN    = 2    # uo_out[2], JA3 -> flash /CS, idles HIGH
SF_UART_PIN  = 3    # uo_out[3], JA4 -> USB-TTL RX, where the answer is printed
SF_DOUT_PIN  = 4    # uo_out[4], JA5 -- host port data out
SF_MISO_PIN  = 8    # uio[0],    JB1 <- flash DO, RELEASED by an open-drain slot

# UART bridge (SPEC 9.1 link). RX arrives on a uio pin for the same reason as
# every other input here. TX goes out on uo_out[1], NOT uo_out[0]: while the
# loader runs, uo_out[0] carries imem_ld_busy (stt_chip.v), which a USB-serial
# adapter would decode as garbage characters at every reset.
BR_RX_PIN    = 8    # uio[0],    JB1 <- adapter TXD, released open drain
BR_TX_PIN    = 1    # uo_out[1], JA2 -> adapter RXD
#
ETH_TDP_PIN  = 0    # uo_out[0], JA1 -- 10BASE-T TD+
ETH_TDM_PIN  = 1    # uo_out[1], JA2 -- 10BASE-T TD-
ETH_DOUT_PIN = 2    # uo_out[2], JA3 -- host port data out
ETH_EVERY_S  = 1.0  # one frame a second
IR_GEN_PIN   = 0    # uo_out[0], JA1 -- the generated IRIG-B (copy)
IR_PPS_PIN   = 1    # uo_out[1], JA2 -- PPS from the decoder
IR_LOCK_PIN  = 2    # uo_out[2], JA3 -- LOCK (copy)
IR_DOUT_PIN  = 3    # uo_out[3], JA4 -- host port data out
IR_LINE_PAD  = 8    # uio[0]: generator -> decoder, through the pad
IR_LOCK_PAD  = 9    # uio[1]: LOCK, read back by the decoder

# UB_DEC_PIN needs no wire. A uio pin is bidirectional and its input path sees
# what the chip drives, so a machine can read its own output back through the
# pad. That is the whole of the self-loopback on this side.


def pad_rows(prog):
    words = list(Format("single5", "grouped", tgt_bits=8).encode(prog)["packed"])
    if len(words) > STT_ROWS:
        raise SystemExit(f"{len(words)} rows, max {STT_ROWS}")
    # SPEC section 10: the host MUST load all 32 rows. A short load leaves the
    # CFGMEM chain rotated; the behavioural imem is padded identically so the
    # FPGA and ASIC paths take the same stream.
    return words, words + [0] * (STT_ROWS - len(words))


# Kit examples on the FPGA. On the board, ui_in belongs to the loader and the
# host port, so an example's INPUTS move to the Pmod JB (uio) pins, and a few
# examples need a constant adjusted for a 15.625 MHz clock. `responder` puts
# stt_responder (a device under test with a known latency list) on JB1/JB2.
FPGA_EXAMPLES = {
    # At 15.625 MHz two sniffer scenarios are beyond the clock's resolution:
    # UART 2% above 921600 (a half-bit is 8.5 clocks, and a clock of rounding
    # eats the +/-2.5% window) and SPI at 5 MHz (3 clocks a bit). Both pass at
    # 45 MHz; the FPGA simulation runs the rest.
    "sniffer": dict(overrides={"LINE0": 8, "LINE1": 9},
                    sim_scenarios=["uart_230400", "uart_460800", "uart_921600",
                                   "uart_903000", "uart_115200", "i2c_1mhz",
                                   "i2c_zeros", "idle", "clock_only", "noise"],
                    pins="line 0 on JB1, line 1 on JB2; flags uart230k..spi on JA1..JA5"),
    # GO stays on ui_in[2] and the wrapper holds it high after loading
    # (ui_set): on a uio pin it would be an input the chip drives, because
    # this example uses the host port (SPEC 11.1).
    "ab_feeds": dict(overrides={"BAUD": None}, ui_set=0x04,
                     pins="feed A on JA1, feed B on JA2; GO held high by the wrapper"),
    "latency_probe": dict(overrides={"ECHO_PIN": 8, "ACK_PIN": 9}, responder=True,
                          pins="REQ on JA1, late flags on JA2..JA5; the responder's "
                               "echo and ACK on JB1, JB2"),
}


def load_example_module(name, f_sys_hz, scenario=None):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(ROOT, "examples", name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for k, v in FPGA_EXAMPLES.get(name, {}).get("overrides", {}).items():
        if k == "BAUD" and v is None:
            v = int(round(f_sys_hz / 10))            # 10 clocks a bit, exactly
        setattr(mod, k, v)
    if hasattr(mod, "SCENARIOS"):
        os.environ["STT_SCENARIO"] = scenario or mod.SCENARIOS[0]
    return mod


def build(nsm, f_sys_hz, which, seconds, period, baud, byte,
          usb_period=10, usb_token=(0x2D, 0x3A),
          sck_div=64, jedec_mid=0x70, baud_out=None, frac=True,
          example=None, scenario=None, spi_send=None, spi_loop=False):
    """Returns everything the ROM and the report need.

    `cores` and `progs` are per machine, index 0 first. A machine with no
    program of its own gets an all-zero one, which decodes to
    `always / WAIT / target 0` -- a self-loop at row 0 that performs no action
    and writes no pin -- but still takes a real configuration, because an
    all-zero config would mean P = 0.
    """
    info = {}
    cores, progs = [], []

    if which == "blink":
        prog = blink_program()
        cload = toggle_divisor(f_sys_hz, seconds, period)
        core = SttCore(
            prog, slots=[("idle", "pp"), ("led", "pp")], ins=("in0", "in1"),
            period=period, cload=(cload, 0, 0),
            # Both start low, so the only pin that ever changes is the LED.
            init_pins=[0, 0],
            sr_width=8, c2load=0, loadk=0,
        )
        cores, progs = [core], [prog]
        info.update(cload=cload, toggle_s=cload * period / f_sys_hz)

        def plan_of(plan):
            plan.drive(0, 1, 0)          # slot 1 -> pin 0: select code 1
            for m in range(nsm):
                for i in range(2):
                    plan.read(m, i, 0)
            return None

    elif which == "uart_tx":
        period, got, err = baud_period(f_sys_hz, baud)
        prog, ref = uart_tx_program(period, byte)
        core = SttCore(
            prog, slots=[("tx", "pp")], ins=("in0", "in1"), period=period,
            # Bit order and the idle/stop level come from the reference core,
            # not from this file.
            shift=ref.shift, fill=ref.fill, loadk=byte, cload=ref.cvals,
            sr_width=8, c2load=0, init_pins=[1],
        )
        cores, progs = [core], [prog]
        info.update(baud_want=baud, baud_got=got, baud_err=err, byte=byte)

        def plan_of(plan):
            plan.drive(0, 0, LB_TX_PIN)
            # Every other pin parks on machine 0 slot 2, which this program
            # never writes. Select code 2 is NOT what those fields reset to,
            # so a chain carrying the wrong content shows up as traffic on
            # pins that should be quiet.
            for pin in range(1, 16):
                plan.drive(0, 2, pin)
            for m in range(nsm):
                for i in range(2):
                    plan.read(m, i, 0)
            return None

    elif which == "spi_flash":
        if nsm < 2:
            raise SystemExit("spi_flash needs --nsm 2: SPI on machine 0, "
                             "UART TX on machine 1")
        period, uart_got, uart_err = baud_period(f_sys_hz, baud)
        spi_ref_core, spi_prog = P_REF.STT_1PIN["spi"](sck_div)
        uart_core_ref, uart_prog = P_REF.STT_1PIN["uart_tx"](period)

        # The SPI reference unchanged. It is already full duplex: ins=["miso"]
        # with fill="in0", so `shift` clocks MOSI out and MISO in together, and
        # `push` delivers each received byte. init_pins leaves CS HIGH, which
        # matters -- the flash ignores everything while CS is high, so a CS
        # that came up low would start the first transaction mid-frame.
        spi_core = SttCore(
            spi_prog, slots=[("mosi", "pp"), ("sck", "pp"), ("cs", "pp")],
            ins=["miso"], period=spi_ref_core.P,
            shift=spi_ref_core.shift, fill=spi_ref_core.fill,
            cload=spi_ref_core.cvals, sr_width=8,
            init_pins=[0, 0, 1],
        )
        # UART TX unchanged too, and here its host-fed `load` is exactly right:
        # the bytes it prints are the ones the SPI machine received. Slot 1 is
        # open drain holding 1, releasing the pin MISO arrives on.
        uart_core = SttCore(
            uart_prog, slots=[("tx", "pp"), ("release", "od")],
            ins=("in0", "in1"), period=period,
            shift=uart_core_ref.shift, fill=uart_core_ref.fill,
            cload=uart_core_ref.cvals, sr_width=8, loadk=0,
            init_pins=[1, 1],
        )
        cores, progs = [spi_core, uart_core], [spi_prog, uart_prog]
        # JEDEC ID: command 9Fh then three bytes clocked in. The SPI program
        # keeps CS low while its TX FIFO has bytes, so four bytes is one
        # transaction; the first byte read back is whatever DO held while the
        # command was going out.
        wseq = list(spi_send) if spi_send else [0x9F, 0x00, 0x00, 0x00]
        # With MOSI jumpered to MISO (--spi-loop) the machine must read back
        # exactly what it sent: that tests the receive path with no flash.
        rseq = list(wseq) if spi_loop else [0xFF, 0xEF, jedec_mid, 0x18]
        info.update(period=period, sck_div=sck_div,
                    sck_hz=f_sys_hz / sck_div, baud_got=uart_got,
                    baud_err=uart_err, baud_want=baud,
                    wseq=wseq, rseq=rseq, jedec_mid=jedec_mid,
                    host=dict(wr_en=1, wsel=0, rsel=0,
                              dout_pin=SF_DOUT_PIN, stb_pin=LB_STB_PIN,
                              din_pin=LB_DIN_PIN, relay_en=1, relay_sel=1))

        def plan_of(plan):
            plan.drive(0, 0, SF_MOSI_PIN)
            plan.drive(0, 1, SF_SCK_PIN)
            plan.drive(0, 2, SF_CS_PIN)
            plan.drive(1, 0, SF_UART_PIN)
            plan.drive(1, 1, SF_MISO_PIN, od=True)     # release it for the flash
            plan.read(0, 0, SF_MISO_PIN)               # machine 0 in0 = MISO
            plan.read(0, 1, SF_MISO_PIN)
            plan.read(1, 0, SF_MISO_PIN)
            plan.read(1, 1, SF_MISO_PIN)
            plan.host_port(SF_DOUT_PIN, LB_STB_PIN, LB_DIN_PIN)
            for pin in range(5, 16):
                if pin != SF_MISO_PIN:
                    plan.drive(0, 2, pin)              # quiet: follows CS
            return None

    elif which == "usb_loopback":

        if nsm < 2:
            raise SystemExit("usb_loopback needs --nsm 2")
        period = usb_period
        tx_core_ref, tx_prog = P_REF.STT_1PIN["usb"](period)
        rx_core_ref, rx_prog = P_REF.stt_usb_rx(period)

        # The transmitter unchanged, but with a second slot that releases the
        # pin D+ comes back on, so an external jumper does not fight the chip.
        tx_core = SttCore(
            tx_prog, slots=[("dp", "pp"), ("dm", "pp")], period=period,
            shift=tx_core_ref.shift, fill=tx_core_ref.fill,
            cload=tx_core_ref.cvals, c2load=tx_core_ref.c2val,
            loadk=tx_core_ref.k, sr_width=8, init_pins=[0, 1],
        )
        rx_core = SttCore(
            rx_prog, slots=[("dec", "pp"), ("release", "od")],
            ins=["dec", "dp"], period=period,
            shift=rx_core_ref.shift, fill=rx_core_ref.fill,
            cload=rx_core_ref.cvals, c2load=rx_core_ref.c2val,
            sr_width=8, loadk=0,
            # slot 1 is open drain holding 1, so the pin D+ arrives on is
            # released; slot 0 drives the decoded bit and is read back.
            init_pins=[0, 1],
        )
        cores, progs = [tx_core, rx_core], [tx_prog, rx_prog]
        pid, field = usb_token
        crc = crc5_usb(bits_lsb(field, 11))
        wseq = [pid, field & 0xFF, field >> 8]
        rseq = [0x80, pid, field & 0xFF, ((field >> 8) & 0x7) | (crc << 3)]
        info.update(period=period, pid=pid, field=field, crc5=crc,
                    wseq=wseq, rseq=rseq, bitrate=f_sys_hz / period,
                    host=dict(wr_en=1, wsel=0, rsel=1,
                              dout_pin=UB_DOUT_PIN, stb_pin=LB_STB_PIN,
                              din_pin=LB_DIN_PIN))

        def plan_of(plan):
            plan.drive(0, 0, UB_DP_PIN)                    # D+
            plan.drive(0, 1, UB_DM_PIN)                    # D-
            plan.drive(1, 1, UB_ARRIVE, od=True)           # release the arrival
            plan.drive(1, 0, UB_DEC_PIN)                   # decoded-bit loopback
            plan.read(1, 0, UB_DEC_PIN)                    # in0 = it, read back
            plan.read(1, 1, UB_ARRIVE)                     # in1 = D+
            plan.read(0, 0, UB_ARRIVE)
            plan.read(0, 1, UB_ARRIVE)
            plan.host_port(UB_DOUT_PIN, LB_STB_PIN, LB_DIN_PIN)
            for pin in range(3, 16):
                if pin not in (UB_ARRIVE, UB_DEC_PIN):
                    plan.drive(0, 2, pin)
            return None

    elif which == "uart_bridge":
        # Machine 0 receives, machine 1 transmits, and NOTHING relays between
        # them but the SPEC 9.1 link: link_in = 1 on machine 1 moves machine
        # 0's `push` into machine 1's TX FIFO. Both programs are the reference
        # ones, unmodified -- a program cannot tell it is linked. No host port
        # is assigned, and none is needed: the only push goes down the link and
        # the only load comes up it.
        if nsm < 2:
            raise SystemExit("uart_bridge needs --nsm 2: RX on machine 0, "
                             "TX on machine 1")
        baud_out = baud_out or baud
        if frac:
            p_in, f_in, got_in, err_in = baud_period_frac(f_sys_hz, baud)
            p_out, f_out, got_out, err_out = baud_period_frac(f_sys_hz, baud_out)
        else:
            p_in, got_in, err_in = baud_period(f_sys_hz, baud)
            p_out, got_out, err_out = baud_period(f_sys_hz, baud_out)
            f_in = f_out = 0
        rx_ref, rx_prog = P_REF.stt_uart_rx(p_in)
        tx_ref, tx_prog = P_REF.stt_uart_tx(p_out)
        # Slot 0 of the receiver is open drain holding 1, which releases the
        # pin the adapter drives (see the loopback program for why a machine
        # with no outputs still needs one).
        rx_core = SttCore(
            rx_prog, slots=[("release", "od")], ins=["rx", "unused"],
            period=p_in, period_frac=f_in, shift=rx_ref.shift,
            fill=rx_ref.fill, cload=rx_ref.cvals, sr_width=8, c2load=0,
            loadk=0, init_pins=[1],
        )
        # Slot 1 of the transmitter is never written and holds 1: the parking
        # driver for the uo_out pins this program does not use.
        tx_core = SttCore(
            tx_prog, slots=[("tx", "pp"), ("park", "pp")], ins=("in0", "in1"),
            period=p_out, period_frac=f_out, shift=tx_ref.shift,
            fill=tx_ref.fill, cload=tx_ref.cvals, sr_width=8, c2load=0,
            loadk=0, init_pins=[1, 1],
        )
        cores, progs = [rx_core, tx_core], [rx_prog, tx_prog]
        info.update(link_in=[0, 1], baud_want=baud, baud_out=baud_out,
                    p_in=p_in, f_in=f_in, got_in=got_in, err_in=err_in,
                    p_out=p_out, f_out=f_out, got_out=got_out,
                    err_out=err_out, frac=frac,
                    rx_pin=BR_RX_PIN, tx_pin=BR_TX_PIN)

        def plan_of(plan):
            plan.drive(1, 0, BR_TX_PIN)                    # m1 tx -> JA2
            plan.drive(0, 0, BR_RX_PIN, od=True)           # release JB1
            plan.read(0, 0, BR_RX_PIN)                     # m0 in0 <- JB1
            plan.read(0, 1, BR_RX_PIN)
            plan.read(1, 0, BR_RX_PIN)                     # unused by TX
            plan.read(1, 1, BR_RX_PIN)
            for pin in range(16):
                if pin in (BR_TX_PIN, BR_RX_PIN):
                    continue
                if pin < 8:
                    plan.drive(1, 1, pin)                  # uo_out: held high
                else:
                    plan.drive(0, 0, pin)                  # uio: released
            return None

    elif which == "eth10":
        # The program, its configuration and the frame all come from
        # examples/eth10_tx.py, so the FPGA runs exactly what the model and
        # RTL checks run. The frame is fed by stt_ethfeed, not stt_hostread:
        # 10BASE-T takes a byte every 32 clocks for the whole frame, and
        # stt_hostread alternates writes with reads (~48 clocks a byte) and
        # holds at most 16 bytes.
        if abs(f_sys_hz - 40e6) > 1:
            raise SystemExit("eth10 needs a 40 MHz clk_sys: --fsys 40e6, and "
                             "the Clocking Wizard regenerated for 40 MHz")
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "eth10_tx", os.path.join(ROOT, "examples", "eth10_tx.py"))
        eth = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(eth)
        os.environ["STT_SCENARIO"] = "frame"
        core = eth.build(40_000_000)["machines"][0]["core"]
        cores, progs = [core], [core.p]
        frame = list(eth.frame_bytes())
        info.update(frame=frame, every=int(ETH_EVERY_S * f_sys_hz),
                    host=dict(wr_en=0, wsel=0, rsel=0, dout_pin=ETH_DOUT_PIN,
                              stb_pin=LB_STB_PIN, din_pin=LB_DIN_PIN))

        def plan_of(plan):
            plan.drive(0, 0, ETH_TDM_PIN)                  # pair slot 0: TD-
            plan.drive(0, 1, ETH_TDP_PIN)                  # pair slot 1: TD+
            plan.host_port(ETH_DOUT_PIN, LB_STB_PIN, LB_DIN_PIN)
            for pin in range(3, 8):
                plan.drive(0, 2, pin)                      # quiet: slot 2 holds 0
            return None

    elif which == "irig_b":
        # Machine 0 GENERATES IRIG-B from one symbol code a bit (bit 0: still
        # high after 2 ms, i.e. a 1 or a marker; bit 1: still high after 5 ms,
        # a marker), fed by stt_ethfeed as a 100-byte frame, repeated. The
        # time it carries is fixed: the chip has no adder to count seconds,
        # and the decoder does not care. Machine 1 is examples/irig_b.py's
        # decoder, unchanged, reading the generator through a uio pad.
        if nsm < 2:
            raise SystemExit("irig_b needs --nsm 2: generator on machine 0, "
                             "decoder on machine 1")
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "irig_b", os.path.join(ROOT, "examples", "irig_b.py"))
        irig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(irig)
        dec = irig.core(f_sys_hz)
        R = Row
        gen_prog = SttProgram([
            R("G0",  "fifo",   "GA",  "G0",  act=["load", "trst", "cload"], pins={0: "hi"}),
            R("GA",  "tmr",    "GAC", "GA",  act=["cdec"]),
            R("GAC", "cz",     "GB",  "GA"),                       # 2 ms
            R("GB",  "srbit",  "GBH", "GBL"),
            R("GBL", "always", "G2",         act=["shift", "cload_b"], pins={0: "lo"}),
            R("GBH", "always", "G2",         act=["shift", "cload_b"]),
            R("G2",  "tmr",    "G2C", "G2",  act=["cdec"]),
            R("G2C", "cz",     "GC",  "G2"),                       # 5 ms
            R("GC",  "srbit",  "GCH", "GCL"),
            R("GCL", "always", "G3",         act=["cload_b"], pins={0: "lo"}),
            R("GCH", "always", "G3",         act=["cload_b"]),
            R("G3",  "tmr",    "G3C", "G3",  act=["cdec"]),
            R("G3C", "cz",     "GD",  "G3"),                       # 8 ms
            R("GD",  "always", "G4",         act=["cload"], pins={0: "lo"}),
            R("G4",  "tmr",    "G4C", "G4",  act=["cdec"]),
            R("G4C", "cz",     "G0",  "G4"),                       # 10 ms
        ])
        p, f = irig.period(f_sys_hz)
        gen = SttCore(gen_prog, slots=[("irig", "pp")], ins=("in0", "in1"),
                      period=p, period_frac=f, shift="right", fill="0",
                      cload=(4, 6, 0), sr_width=8, c2load=0, init_pins=[0])
        cores, progs = [gen, dec], [gen_prog, dec.p]
        t = irig.START
        sym = irig.frame_symbols(t["year"], t["day"], t["h"], t["m"], t["s"])
        codes = [{0: 0, 1: 1, "M": 3}[v] for v in sym]
        info.update(frame=codes, every=0, feed_sel=0,
                    when=f"20{t['year']:02d} day {t['day']} {t['h']:02d}:{t['m']:02d}:{t['s']:02d}",
                    host=dict(wr_en=0, wsel=0, rsel=1, dout_pin=IR_DOUT_PIN,
                              stb_pin=LB_STB_PIN, din_pin=LB_DIN_PIN))

        def plan_of(plan):
            plan.drive(0, 0, IR_LINE_PAD)                  # generator -> pad
            plan.drive(0, 0, IR_GEN_PIN)                   # and a copy on JA1
            plan.drive(1, 0, IR_PPS_PIN)                   # PPS on JA2
            plan.drive(1, 1, IR_LOCK_PAD)                  # LOCK -> pad
            plan.drive(1, 1, IR_LOCK_PIN)                  # and a copy on JA3
            plan.read(1, 0, IR_LINE_PAD)                   # decoder in0 = IRIG
            plan.read(1, 1, IR_LOCK_PAD)                   # decoder in1 = LOCK
            plan.host_port(IR_DOUT_PIN, LB_STB_PIN, LB_DIN_PIN)
            for pin in range(4, 8):
                plan.drive(0, 2, pin)                      # quiet
            return None

    elif which == "example":
        if example not in FPGA_EXAMPLES:
            raise SystemExit(f"--example: one of {sorted(FPGA_EXAMPLES)}")
        spec_ex = FPGA_EXAMPLES[example]
        mod = load_example_module(example, f_sys_hz, scenario)
        design = mod.build(int(round(f_sys_hz)))
        machines = design["machines"]
        if nsm < len(machines):
            raise SystemExit(f"{example} needs --nsm {len(machines)}")
        cores = [m["core"] for m in machines]
        progs = [c.p for c in cores]
        sys.path.insert(0, HERE)
        import stt_build
        host = None
        if stt_build.uses_host(design):
            used = {pin for _, _, pin in design.get("drive", [])}
            dout = max(p for p in range(8) if p not in used)
            host = dict(wr_en=0, wsel=0, rsel=0, dout_pin=dout,
                        stb_pin=LB_STB_PIN, din_pin=LB_DIN_PIN)
        feed = design.get("host_bytes", {})
        if len(feed) > 1:
            raise SystemExit("the FPGA frame feeder feeds one machine")
        feed_sel, frame = (next(iter(feed.items())) if feed else (0, [0]))
        lat = list(getattr(mod, "LATENCIES", [])) if spec_ex.get("responder") else []
        info.update(link_in=[m.get("link_in", 0) for m in machines],
                    example=example, scenario=os.environ.get("STT_SCENARIO"),
                    pins=spec_ex["pins"], design=design,
                    frame=list(frame), feed_sel=int(feed_sel),
                    every=int(f_sys_hz) if feed else 0, feed=bool(feed),
                    responder=lat, ui_set=spec_ex.get("ui_set", 0),
                    host=host or dict(wr_en=0, wsel=0, rsel=0, dout_pin=7,
                                      stb_pin=LB_STB_PIN, din_pin=LB_DIN_PIN))

        def plan_of(plan):
            for mk, slot, pin in design.get("drive", []):
                plan.drive(mk, slot, pin,
                           od=machines[mk]["core"].slots[slot][1] == "od")
            for mk, i, pin in design.get("read", []):
                plan.read(mk, i, pin)
            if host:
                plan.host_port(host["dout_pin"], LB_STB_PIN, LB_DIN_PIN)
            return None

    else:                                 # loopback

        if nsm < 2:
            raise SystemExit("loopback needs --nsm 2: TX on machine 0, "
                             "RX on machine 1")
        period, got, err = baud_period(f_sys_hz, baud)
        tx_prog, tx_ref = uart_tx_program(period, byte)
        rx_ref, rx_prog = P_REF.STT_1PIN["uart_rx"](period)

        tx_core = SttCore(
            tx_prog, slots=[("tx", "pp")], ins=("in0", "in1"), period=period,
            shift=tx_ref.shift, fill=tx_ref.fill, loadk=byte,
            cload=tx_ref.cvals, sr_width=8, c2load=0, init_pins=[1],
        )
        # The RX reference declares slots=[] -- it drives nothing, it only
        # reads in0 and pushes. But the hardware always has NSLOT slots per
        # machine, and every pin's output select names SOME driver, so the pin
        # the loop arrives on would be driven by whatever slot its select
        # happens to hold. Giving machine 1 one OPEN-DRAIN slot that holds 1
        # releases that pin: pin_oe = ~od_mask | ~pinv = 0. Without this an
        # external jumper fights the chip's own driver.
        rx_core = SttCore(
            rx_prog, slots=[("rx_pullup", "od")], ins=("rx", "unused"),
            period=period, shift=rx_ref.shift, fill=rx_ref.fill,
            cload=rx_ref.cvals, sr_width=8, c2load=0, loadk=0,
            init_pins=[1],
        )
        cores, progs = [tx_core, rx_core], [tx_prog, rx_prog]
        info.update(baud_want=baud, baud_got=got, baud_err=err, byte=byte,
                    tx_pin=LB_TX_PIN, rx_pin=LB_RX_PIN,
                    dout_pin=LB_DOUT_PIN, stb_pin=LB_STB_PIN,
                    din_pin=LB_DIN_PIN)

        def plan_of(plan):
            plan.drive(0, 0, LB_TX_PIN)                    # m0 slot 0 -> JA1
            plan.drive(1, 0, LB_RX_PIN, od=True)           # release JB1
            plan.read(1, 0, LB_RX_PIN)                     # m1 in0 <- JB1
            plan.read(1, 1, LB_RX_PIN)
            plan.read(0, 0, LB_RX_PIN)                     # unused by TX
            plan.read(0, 1, LB_RX_PIN)
            # machine 1 pushes, so SPEC 11.2 requires a host port; it is also
            # the only way to see what RX received, since RX drives no pin.
            plan.host_port(LB_DOUT_PIN, LB_STB_PIN, LB_DIN_PIN)
            for pin in range(2, 16):
                if pin != LB_RX_PIN:
                    plan.drive(0, 2, pin)                  # quiet, select 2
            return None

    period = cores[0].P
    plan = PinPlan(nsm=nsm)
    plan_of(plan)
    link_in = list(info.get("link_in", [])) + [0] * nsm
    sel, nsel = plan.chain(progs + [None] * (nsm - len(progs)),
                           link_in[:nsm])

    imem_n, cfg_n = ROW_W * STT_ROWS, CFG_BITS
    imem_bits = cfg_bits = 0
    rows0 = None
    for m in range(nsm):
        if m < len(progs):
            words, padded = pad_rows(progs[m])
            if rows0 is None:
                rows0 = words
            one = 0
            for i, w in enumerate(padded):
                one |= w << (ROW_W * i)
            imem_bits |= one << (m * imem_n)
            cfg_bits |= config_word(cores[m], link_in=link_in[m]) << (m * cfg_n)
        else:
            cfg_bits |= config_word(cores[0]) << (m * cfg_n)

    return dict(cores=cores, progs=progs, core=cores[0], prog=progs[0],
                words=rows0, cload=info.get("cload", 0),
                which=which, info=info,
                imem_bits=imem_bits, imem_n=imem_n,
                cfg_bits=cfg_bits, cfg_n=cfg_n, nsm=nsm,
                sel_bits=sel, sel_n=nsel, period=period, f_sys=f_sys_hz)


def seq_word(seq):
    """Bytes packed so index 0 is the low byte, which is how the RTL slices."""
    v = 0
    for k, b in enumerate(seq):
        v |= (b & 0xFF) << (8 * k)
    return v


def vh(b, name, nbits):
    """A Verilog localparam holding `nbits` of `b`, LSB presented first."""
    return f"localparam [{nbits - 1}:0] {name} = {nbits}'b{b:0{nbits}b};"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fclk", type=float, default=125e6, help="board clock Hz")
    ap.add_argument("--div", type=int, default=8, help="stt_fpga_top DIV")
    ap.add_argument("--fsys", type=float, default=None,
                    help="clk_sys in Hz, overriding --fclk/--div: for a "
                         "Clocking Wizard output that is not 125 MHz divided "
                         "by a whole number (eth10 needs 40 MHz)")
    ap.add_argument("--nsm", type=int, default=1)
    ap.add_argument("--program",
                    choices=("blink", "uart_tx", "loopback", "usb_loopback",
                             "spi_flash", "uart_bridge", "eth10", "irig_b",
                             "example"),
                    default="blink",
                    help="blink is the known-good fallback: if it stops "
                         "working, something regressed rather than the new "
                         "program being wrong")
    ap.add_argument("--baud", type=int, default=None,
                    help="UART baud. Default 9600, or 115200 for uart_bridge, "
                         "where it is the receive side")
    ap.add_argument("--baud-out", type=int, default=None,
                    help="uart_bridge transmit baud; default the same as "
                         "--baud. Slower than --baud breaks the link's rate "
                         "rule (SPEC 9.1) on bursts")
    ap.add_argument("--no-frac", dest="frac", action="store_false",
                    help="uart_bridge: integer periods only (period_frac = 0), "
                         "to compare against SPEC 8.4.1")
    ap.add_argument("--sck-div", type=int, default=64,
                    help="clocks per SCK period for spi_flash. 64 at "
                         "15.625 MHz is 244 kHz -- slow on purpose, so an "
                         "analyzer trace is unambiguous and timing is off the "
                         "suspect list on the first attempt.")
    ap.add_argument("--jedec-mid", type=lambda x: int(x, 0), default=0x70,
                    help="expected middle JEDEC byte: 0x70 for the "
                         "W25Q128JV-DTR datasheet in hand, 0x40 for the "
                         "IQ/JQ variant. Only affects what the LED counts.")
    ap.add_argument("--usb-period", type=int, default=10,
                    help="clocks per USB bit cell. The receiver needs at "
                         "least 9: it drives each decoded bit on a pin and "
                         "reads it back through the two-cycle synchronizer "
                         "before `shift` can take it.")
    ap.add_argument("--byte", type=lambda x: int(x, 0), default=None,
                    help="byte to transmit. Default 0x55 for uart_tx and 0x47 "
                         "for loopback -- see the notes in the header")
    ap.add_argument("--seconds", type=float, default=0.5,
                    help="seconds per LED toggle")
    ap.add_argument("--period", type=int, default=TIMER_MAX,
                    help="timer period P, in divided-clock cycles")
    ap.add_argument("--example", default=None,
                    help="with --program example: which kit example "
                         f"({', '.join(sorted(FPGA_EXAMPLES))})")
    ap.add_argument("--scenario", default=None,
                    help="with --program example: the example's scenario")
    ap.add_argument("--spi-send", default=None,
                    help="spi_flash: comma-separated hex bytes to send, e.g. 9F,A5,3C,0F")
    ap.add_argument("--spi-loop", action="store_true",
                    help="spi_flash: expect to read back what was sent (MOSI jumpered to MISO)")
    ap.add_argument("-o", "--out", default=None)
    a = ap.parse_args()

    f_sys = a.fsys if a.fsys else a.fclk / a.div
    baud = a.baud if a.baud is not None else (
        115200 if a.program == "uart_bridge" else 9600)
    # 0x55 is right for a TX-only test: it alternates, so baud error shows up
    # as visibly wrong characters. It is the WRONG choice once RX is in the
    # loop, because 0x55 bit-reversed is 0xAA, which is also ~0x55 -- so a
    # bit-order fault and an inversion fault produce the SAME wrong byte and
    # cannot be told apart. 0x47 has no such collision: reversed it is 0xE2,
    # complemented 0xB8, shifted 0x8E or 0x23, all distinct from each other
    # and from 0x00 and 0xFF. It also has a run of three identical bits, where
    # baud error accumulates fastest, and it is ASCII 'G', so the same stream
    # is still readable on a terminal.
    byte = a.byte if a.byte is not None else (0x47 if a.program == "loopback"
                                              else 0x55)
    spi_send = [int(x, 16) for x in a.spi_send.split(",")] if a.spi_send else None
    d = build(a.nsm, f_sys, a.program, a.seconds, a.period, baud, byte,
              usb_period=a.usb_period, sck_div=a.sck_div,
              jedec_mid=a.jedec_mid, baud_out=a.baud_out, frac=a.frac,
              example=a.example, scenario=a.scenario, spi_send=spi_send,
              spi_loop=a.spi_loop)
    i = d["info"]

    if a.program == "blink":
        what = (f"//   timer period P     {d['period']} cycles = "
                f"{d['period'] / f_sys * 1e3:.3f} ms\n"
                f"//   counter 1 reload   {d['cload']} timer ticks\n"
                f"//   LED toggles every  {i['toggle_s']:.3f} s"
                f"  -> {1 / (2 * i['toggle_s']):.3f} Hz blink")
    elif a.program == "spi_flash":
        what = (f"//   SCK                {i['sck_hz'] / 1e3:.1f} kHz "
                f"(divisor {i['sck_div']}), SPI mode 0\n"
                f"//   UART               {i['baud_got']:.2f} baud "
                f"({i['baud_err'] * 100:+.4f}%)\n"
                f"//   machine 0          spi, MOSI pin {SF_MOSI_PIN} (JA1), "
                f"SCK pin {SF_SCK_PIN} (JA2), CS pin {SF_CS_PIN} (JA3)\n"
                f"//   machine 1          uart_tx, pin {SF_UART_PIN} (JA4)\n"
                f"//   MISO               pin {SF_MISO_PIN} (JB1), released\n"
                f"//   sends              "
                f"{[hex(x) for x in i['wseq']]} (JEDEC ID, 9Fh + 3)\n"
                f"//   expects            {[hex(x) for x in i['rseq']]}")
    elif a.program == "usb_loopback":
        what = (f"//   bit cell P         {d['period']} cycles = "
                f"{i['bitrate'] / 1e6:.4f} Mbit/s\n"
                f"//   token              PID 0x{i['pid']:02X}, "
                f"field 0x{i['field']:03X}, CRC5 0x{i['crc5']:02X}\n"
                f"//   machine 0          usb_ls_token_tx, D+ pin {UB_DP_PIN} "
                f"(JA1), D- pin {UB_DM_PIN} (JA2)\n"
                f"//   machine 1          usb_rx, D+ arrives pin {UB_ARRIVE} "
                f"(JB1), decoded bit loops on pin {UB_DEC_PIN} (JB2)\n"
                f"//   host writes        "
                f"{[hex(x) for x in i['wseq']]} -> machine 0\n"
                f"//   host expects       "
                f"{[hex(x) for x in i['rseq']]} <- machine 1")
    elif a.program == "uart_bridge":
        what = (f"//   machine 0          uart_rx  <- pin {i['rx_pin']} (uio[0], "
                f"JB1), released open-drain\n"
                f"//     P {i['p_in']}, F {i['f_in']}  -> {i['got_in']:.2f} baud "
                f"({i['err_in'] * 100:+.4f}% vs {i['baud_want']})\n"
                f"//   machine 1          uart_tx  -> pin {i['tx_pin']} "
                f"(uo_out[{i['tx_pin']}], JA{i['tx_pin'] + 1}), link_in = 1\n"
                f"//     P {i['p_out']}, F {i['f_out']}  -> {i['got_out']:.2f} baud "
                f"({i['err_out'] * 100:+.4f}% vs {i['baud_out']})\n"
                f"//   relay              none: machine 0's push feeds machine "
                f"1's TX FIFO (SPEC 9.1)\n"
                f"//   host port          not assigned")
    elif a.program == "example":
        what = (f"//   example            examples/{i['example']}.py"
                + (f", scenario {i['scenario']}" if i.get('scenario') else "") + "\n"
                f"//   pins               {i['pins']}\n"
                f"//   host bytes         {'fed by stt_ethfeed, once a second' if i['feed'] else 'none'}"
                + ("\n//   responder          stt_responder, latencies " + str(i['responder']) if i.get('responder') else ""))
    elif a.program == "irig_b":
        what = (f"//   IRIG-B             0.5 ms tick, P {d['period']}\n"
                f"//   machine 0          generator, a fixed frame ({i['when']}) "
                f"fed by stt_ethfeed; out on uio[0] and JA{IR_GEN_PIN + 1}\n"
                f"//   machine 1          examples/irig_b.py decoder; PPS JA{IR_PPS_PIN + 1}, "
                f"LOCK JA{IR_LOCK_PIN + 1} (and uio[1], read back)\n"
                f"//   host port          dout pin {IR_DOUT_PIN} (JA4), stb ui_in[7], din ui_in[6]")
    elif a.program == "eth10":
        what = (f"//   10BASE-T transmit  4 clocks a bit at 40 MHz; link pulse every 16 ms\n"
                f"//   machine 0          eth10_tx (examples/eth10_tx.py), TD+ pin "
                f"{ETH_TDP_PIN} (JA1), TD- pin {ETH_TDM_PIN} (JA2)\n"
                f"//   frame              {len(i['frame'])} bytes incl. preamble and "
                f"FCS, every {ETH_EVERY_S:g} s, fed by stt_ethfeed\n"
                f"//   host port          dout pin {ETH_DOUT_PIN} (JA3), stb ui_in[7], din ui_in[6]")
    elif a.program == "loopback":
        what = (f"//   bit period P       {d['period']} cycles = "
                f"{d['period'] / f_sys * 1e6:.3f} us\n"
                f"//   baud achieved      {i['baud_got']:.2f}"
                f"  ({i['baud_err'] * 100:+.4f}%)\n"
                f"//   byte              0x{i['byte']:02X}, LSB first\n"
                f"//   machine 0          uart_tx  -> pin {i['tx_pin']} "
                f"(uo_out[{i['tx_pin']}], JA{i['tx_pin'] + 1})\n"
                f"//   machine 1          uart_rx  <- pin {i['rx_pin']} "
                f"(uio[{i['rx_pin'] - 8}], JB{i['rx_pin'] - 7}), released "
                f"open-drain\n"
                f"//   host port          dout pin {i['dout_pin']}, "
                f"stb pin {i['stb_pin']}, din pin {i['din_pin']}")
    else:
        what = (f"//   bit period P       {d['period']} cycles = "
                f"{d['period'] / f_sys * 1e6:.3f} us\n"
                f"//   baud requested     {i['baud_want']}\n"
                f"//   baud achieved      {i['baud_got']:.2f}"
                f"  ({i['baud_err'] * 100:+.4f}%)\n"
                f"//   byte transmitted   0x{i['byte']:02X}, LSB first, "
                f"continuously\n"
                f"//   TX pin             uo_out[0] = Pmod JA pin 1")
    real = i.get("toggle_s", 0)

    # The exact command that reproduces this file, rebuilt from the parsed
    # arguments rather than from sys.argv, so it is canonical and complete
    # whatever mix of flags and defaults was typed. scripts/check_rom_fresh.py
    # re-runs it and diffs, which is what stops a tracked ROM drifting behind
    # the generator -- as it did once, when stt_fpga_top gained references to
    # localparams the committed stt_rom.vh did not yet define.
    defaults = {act.dest: act.default for act in ap._actions}
    repro = ["python3", "scripts/gen_fpga_rom.py"]
    for dest in ("program", "example", "scenario", "spi_send", "spi_loop",
                 "nsm", "div", "fclk", "fsys", "baud", "baud_out", "frac",
                 "byte", "sck_div", "jedec_mid", "usb_period", "period",
                 "seconds"):
        val = getattr(a, dest, None)
        if val is None or val == defaults.get(dest):
            continue
        flag = "--" + dest.replace("_", "-")
        if dest == "frac":
            repro.append("--no-frac")
        elif dest == "spi_loop":
            repro.append("--spi-loop")
        elif dest in ("byte", "jedec_mid"):
            repro += [flag, hex(val)]
        else:
            repro += [flag, (f"{val:.0f}" if dest == "fsys" else f"{val:g}")
                      if isinstance(val, float) else str(val)]
    repro += ["-o", a.out or "rtl2/stt_rom.vh"]
    repro_line = " ".join(repro)

    head = f"""// GENERATED by scripts/gen_fpga_rom.py -- do not edit.
//
// Reproduce with:
//   {repro_line}
//
// FPGA bring-up only. Not part of the ASIC submission.
//
// Board clock {a.fclk / 1e6:g} MHz / DIV {a.div} = {f_sys / 1e6:.6g} MHz.
// EVERY timing number below is against that divided clock, not the board's.
//
//   program            {a.program}, {len(d['words'])} rows, padded to {STT_ROWS} (SPEC section 10)
//   machines           {a.nsm}
{what}
//
// Streams are shifted LEAST-SIGNIFICANT BIT FIRST, which is what
// rowenc.pack and the staging register in stt_imem.v agree on. Bit i of
// each vector is presented on cycle i.
"""
    # Host-port driver settings, and how fast the LED should blink. The LED
    # toggles once per 2^LED_BIT correctly received bytes, so the bit is chosen
    # from the byte rate to land near 1.5 Hz whatever the protocol.
    host = i.get("host", dict(wr_en=0, wsel=0, rsel=1,
                              dout_pin=LB_DOUT_PIN, stb_pin=LB_STB_PIN,
                              din_pin=LB_DIN_PIN))
    wseq = i.get("wseq", [0])
    rseq = i.get("rseq", [i.get("byte", 0)])
    if a.program == "usb_loopback":
        byte_rate = i["bitrate"] / 33 * 4        # 4 bytes per 33-bit packet
    elif a.program == "loopback":
        byte_rate = f_sys / d["period"] / 11     # one byte per 11 bit times
    else:
        byte_rate = 0
    # Idle between write sequences, counted in FRAMES, not in clocks. A frame
    # is the 16-clock host transaction of SPEC 11.2 plus stt_hostread's
    # inter-frame turnaround, ~24 clocks in total, so a gap of N frames is
    # roughly 24*N system clocks. The two expressions below look like they are
    # in different units because they are written from different ends: the USB
    # one was chosen as a bit-time multiple and happens to be generous once
    # converted, the SPI one is derived in clocks and divided by 24 to land in
    # frames. Neither is a clock count. (The USB value is load-bearing -- it is
    # the pacing that fixed the idle-gap bug on hardware -- so it is left at the
    # value that was validated rather than retuned to the units it is in.)
    #   usb_loopback: enough for the line to go idle so the receiver can see
    #                 end of packet.
    #   spi_flash:    enough for the UART to finish printing the four bytes of
    #                 the previous transaction before the next one starts,
    #                 since SPI produces bytes far faster than 9600 baud
    #                 drains them and the relay would otherwise stall on a
    #                 permanently full TX FIFO.
    if a.program == 'usb_loopback':
        # 160 frames ~= 3840 clocks ~= 384 bit times at period 10. Far more than
        # the >7 bit times end-of-packet needs; the margin is what hardware ran.
        wgap = 16 * d['period']
    elif a.program == 'spi_flash':
        wgap = min(65535, int(4 * 11 * i['period'] / 24) + 200)
    else:
        wgap = 0
    led_bit = 8
    if byte_rate > 0:
        import math
        led_bit = max(1, min(31, round(math.log2(max(1.0, byte_rate / 3.0)))))

    body = "\n".join([
        head,
        f"localparam integer STT_ROM_NSM   = {a.nsm};",
        # Emitted so the testbench can assert the bit period without anyone
        # re-typing it. A hand-copied timing constant that disagrees with the
        # ROM is the same class of bug as a hand-copied bit stream.
        f"localparam integer STT_ROM_PERIOD = {d['period']};",
        # The UART bit period, when a program has a UART on a second machine
        # and STT_ROM_PERIOD is something else. spi_flash's PERIOD is the SPI
        # timer period; its UART runs at this one.
        f"localparam integer STT_ROM_UART_P = {i.get('period', 0) if a.program == 'spi_flash' else 0};",
        f"localparam integer STT_ROM_IS_UART = {1 if a.program in ('uart_tx', 'loopback') else 0};",
        f"localparam integer STT_ROM_IS_LOOPBACK = {1 if a.program in ('loopback', 'usb_loopback') else 0};",
        f"localparam integer STT_ROM_IS_USB = {1 if a.program == 'usb_loopback' else 0};",
        # The bridge: which pin carries TX (the LED shows traffic on it), and
        # both line rates, so the testbench drives and checks the wire at the
        # baud a PC would use rather than at a cycle count copied from here.
        f"localparam integer STT_ROM_IS_BRIDGE = {1 if a.program == 'uart_bridge' else 0};",
        # 10BASE-T and IRIG-B: the frame stt_ethfeed writes, where, and how often.
        f"localparam integer STT_ROM_IS_ETH = {1 if a.program == 'eth10' else 0};",
        f"localparam integer STT_ROM_IS_IRIG = {1 if a.program == 'irig_b' else 0};",
        f"localparam integer STT_ROM_FEED_EN = {1 if a.program in ('eth10', 'irig_b') or i.get('feed') else 0};",
        f"localparam [2:0]   STT_ROM_FEED_SEL = 3'd{i.get('feed_sel', 0)};",
        f"localparam integer STT_ROM_IRIG_LOCK = {IR_LOCK_PIN};",
        # Kit examples, and the latency probe's device under test.
        f"localparam integer STT_ROM_IS_EXAMPLE = {1 if a.program == 'example' else 0};",
        f"localparam [7:0]   STT_ROM_UI_SET = 8'h{i.get('ui_set', 0):02X};",
        f"localparam integer STT_ROM_PROBE = {1 if i.get('responder') else 0};",
        f"localparam integer STT_ROM_PROBE_N = {max(1, len(i.get('responder', [])))};",
        vh(sum((v & 0xFFFF) << (16 * k) for k, v in enumerate(i.get('responder', []) or [0])),
           "STT_ROM_PROBE_LAT", 16 * max(1, len(i.get('responder', [])))),
        f"localparam integer STT_ROM_ETH_N = {len(i.get('frame', [0]))};",
        vh(seq_word(i.get('frame', [0])), "STT_ROM_ETH_FRAME", 8 * len(i.get('frame', [0]))),
        f"localparam [31:0]  STT_ROM_ETH_EVERY = 32'd{i.get('every', 0)};",
        f"localparam integer STT_ROM_BRIDGE_TX = {i.get('tx_pin', 1)};",
        f"localparam integer STT_ROM_BAUD_IN  = {i.get('baud_want', 0) if a.program == 'uart_bridge' else 0};",
        f"localparam integer STT_ROM_BAUD_OUT = {i.get('baud_out', 0) if a.program == 'uart_bridge' else 0};",
        # What the host-port driver should do. A program with no host port in
        # its pin plan simply reads rx_ne = 0 for ever, so these are harmless
        # when unused.
        f"localparam integer STT_ROM_HOST_WREN = {host['wr_en']};",
        f"localparam [2:0]   STT_ROM_HOST_WSEL = 3'd{host['wsel']};",
        f"localparam [2:0]   STT_ROM_HOST_RSEL = 3'd{host['rsel']};",
        f"localparam integer STT_ROM_HOST_NW   = {len(wseq)};",
        f"localparam integer STT_ROM_HOST_NR   = {len(rseq)};",
        vh(seq_word(wseq), "STT_ROM_HOST_WSEQ", 8 * len(wseq)),
        vh(seq_word(rseq), "STT_ROM_HOST_RSEQ", 8 * len(rseq)),
        f"localparam integer STT_ROM_HOST_DOUT = {host['dout_pin']};",
        f"localparam [15:0]  STT_ROM_HOST_WGAP = 16'd{wgap};",
        f"localparam integer STT_ROM_HOST_RELAY = {host.get('relay_en', 0)};",
        f"localparam [2:0]   STT_ROM_HOST_RSLOT = 3'd{host.get('relay_sel', 1)};",
        f"localparam integer STT_ROM_LED_BIT   = {led_bit};",
        f"localparam [7:0]   STT_ROM_BYTE   = 8'h{i.get('byte', 0):02X};",
        f"localparam integer STT_ROM_IMEM_N = {d['imem_n']};",
        f"localparam integer STT_ROM_CFG_N  = {d['cfg_n']};",
        f"localparam integer STT_ROM_SEL_N  = {d['sel_n']};",
        "",
        vh(d["imem_bits"], "STT_ROM_IMEM", d["imem_n"] * a.nsm),
        vh(d["cfg_bits"], "STT_ROM_CFG", d["cfg_n"] * a.nsm),
        vh(d["sel_bits"], "STT_ROM_SEL", d["sel_n"]),
        "",
    ])

    if a.out:
        with open(os.path.join(ROOT, a.out), "w") as f:
            f.write(body)
        print(f"wrote {a.out}")
    else:
        print(body)

    print(f"  program        {a.program}")
    print(f"  rows           {len(d['words'])} -> padded {STT_ROWS}")
    print(f"  imem stream    {d['imem_n']} bits")
    print(f"  config stream  {d['cfg_n']} bits")
    print(f"  pin chain      {d['sel_n']} bits  (nsm={a.nsm})")
    print(f"  f_sys          {f_sys / 1e6:.6g} MHz")
    if a.program == "blink":
        print(f"  P              {d['period']} = {d['period'] / f_sys * 1e3:.3f} ms")
        print(f"  cload          {d['cload']} ticks -> toggle every {real:.3f} s")
    elif a.program == "spi_flash":
        print(f"  SCK            {i['sck_hz'] / 1e3:.1f} kHz "
              f"(divisor {i['sck_div']}), mode 0")
        print(f"  UART           {i['baud_got']:.2f} baud "
              f"({i['baud_err'] * 100:+.4f}%) on pin {SF_UART_PIN}")
        print(f"  sends          {[hex(x) for x in i['wseq']]}")
        print(f"  expects        {[hex(x) for x in i['rseq']]}")
        print(f"  MOSI pin {SF_MOSI_PIN} (JA1), SCK pin {SF_SCK_PIN} (JA2), "
              f"CS pin {SF_CS_PIN} (JA3), MISO pin {SF_MISO_PIN} (JB1)")
    elif a.program == "usb_loopback":
        print(f"  P              {d['period']} cycles per bit "
              f"({i['bitrate'] / 1e6:.4f} Mbit/s)")
        print(f"  token          PID 0x{i['pid']:02X}, field 0x{i['field']:03X}, "
              f"CRC5 0x{i['crc5']:02X}")
        print(f"  host writes    {[hex(x) for x in i['wseq']]} -> machine 0")
        print(f"  host expects   {[hex(x) for x in i['rseq']]} <- machine 1")
        print(f"  D+ pin {UB_DP_PIN} (JA1), D- pin {UB_DM_PIN} (JA2), "
              f"arrives pin {UB_ARRIVE} (JB1), decoded pin {UB_DEC_PIN} (JB2)")
    elif a.program == "uart_bridge":
        print(f"  machine 0      uart_rx <- pin {BR_RX_PIN} (JB1), P {i['p_in']} "
              f"F {i['f_in']}: {i['got_in']:.2f} baud ({i['err_in'] * 100:+.4f}%)")
        print(f"  machine 1      uart_tx -> pin {BR_TX_PIN} (JA2), P {i['p_out']} "
              f"F {i['f_out']}: {i['got_out']:.2f} baud ({i['err_out'] * 100:+.4f}%)")
        print(f"  link           machine 0 push -> machine 1 TX FIFO; no host port")
    elif a.program == "example":
        print(f"  example        {i['example']}  ({i['pins']})")
    elif a.program == "irig_b":
        print(f"  IRIG-B         generator m0 -> uio[0] -> decoder m1; frame {i['when']}")
        print(f"  pins           gen JA1, PPS JA2, LOCK JA3, host dout JA4")
    elif a.program == "eth10":
        print(f"  10BASE-T TX    TD+ pin {ETH_TDP_PIN} (JA1), TD- pin {ETH_TDM_PIN} (JA2)")
        print(f"  frame          {len(i['frame'])} bytes, every {ETH_EVERY_S:g} s")
        print(f"  host port      dout {ETH_DOUT_PIN}, stb 7, din 6 (stt_ethfeed)")
    elif a.program == "loopback":
        print(f"  P              {d['period']} cycles = "
              f"{d['period'] / f_sys * 1e6:.3f} us per bit")
        print(f"  baud           {i['baud_want']} requested, "
              f"{i['baud_got']:.2f} achieved ({i['baud_err'] * 100:+.4f}%)")
        print(f"  byte           0x{i['byte']:02X} "
              f"(reversed 0x{int(format(i['byte'], '08b')[::-1], 2):02X}, "
              f"complement 0x{~i['byte'] & 0xFF:02X})")
        print(f"  machine 0      uart_tx -> pin {i['tx_pin']}")
        print(f"  machine 1      uart_rx <- pin {i['rx_pin']} (open drain, released)")
        print(f"  host port      dout {i['dout_pin']}, stb {i['stb_pin']}, "
              f"din {i['din_pin']}")
    else:
        print(f"  P              {d['period']} cycles = "
              f"{d['period'] / f_sys * 1e6:.3f} us per bit")
        print(f"  baud           {i['baud_want']} requested, "
              f"{i['baud_got']:.2f} achieved ({i['baud_err'] * 100:+.4f}%)")
        print(f"  byte           0x{i['byte']:02X}, LSB first, continuous")
        print(f"  TX             slot 0 -> pin {LB_TX_PIN} "
              f"(uo_out[{LB_TX_PIN}], JA{LB_TX_PIN + 1})")
        print( "  parked         pins 1..15 -> machine 0 slot 2, select code 2")
    print(f"  first 3 words  {[hex(w) for w in d['words'][:3]]}")


if __name__ == "__main__":
    main()
