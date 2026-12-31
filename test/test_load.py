"""Load any image from scripts/stt_build.py into tt_um_stt and record its pins.

Driven by scripts/stt_build.py --rtl, which passes:
  STT_IMAGE     image.json (stt_build.py --emit)
  STT_EXAMPLE   the example file, for its stimulus and watched pins
  STT_CYCLES    clocks to run after loading
  STT_TRACE     where to write the recorded pins (JSON)
  STT_CLOCK_HZ  the clock the image was built for

The chip is loaded and talked to by host/stt_host.py, unmodified -- the same
generators a board would run -- so this also tests the host code. Pins only:
it runs on the gate-level netlist as well as the RTL.
"""
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in ("isa_bench", os.path.join("rtl2", "tb"), "host"):
    sys.path.insert(0, os.path.join(ROOT, p))

import cocotb                                   # noqa: E402
from cocotb.clock import Clock                  # noqa: E402
from cocotb.triggers import RisingEdge, Timer   # noqa: E402

import stt_host                                 # noqa: E402


def _example():
    spec = importlib.util.spec_from_file_location("stt_example", os.environ["STT_EXAMPLE"])
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _host_session(image, rx):
    uo = 0
    if image.get("host_bytes"):
        uo = yield from stt_host.write_bytes(image, uo)
    # Filled as bytes arrive, so a session the cycle budget cuts short
    # (one draining a machine that never stops pushing) still reports them.
    for k, n in image.get("host_read", {}).items():
        rx[k] = []
        _, uo = yield from stt_host.read_bytes(image, int(k), n, uo, sink=rx[k])
    return rx


@cocotb.test()
async def load_and_run(dut):
    image = json.load(open(os.environ["STT_IMAGE"]))
    clock_hz = float(os.environ.get("STT_CLOCK_HZ", image["clock_hz"]))
    cycles = int(os.environ["STT_CYCLES"])
    design = _example().build(int(clock_hz))
    stim = design.get("stimulus")
    device = design.get("device")
    watch = design.get("watch", {})

    period_ps = round(1e12 / clock_hz)
    period_ps -= period_ps % 2
    cocotb.start_soon(Clock(dut.clk, period_ps, unit="ps").start())

    async def clock(ui, uio):
        dut.ui_in.value = ui
        dut.uio_in.value = uio
        await RisingEdge(dut.clk)
        await Timer(period_ps // 2, unit="ps")      # the falling edge
        return int(dut.uo_out.value)

    dut.ena.value = 1
    dut.ui_in.value = 0
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    for _ in range(5):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await Timer(period_ps // 2, unit="ps")

    if os.environ.get("STT_HOST_LOG"):
        stt_host.LOG = []
    steps, uo, n_load = stt_host.load(image), 0, 0
    while True:
        try:
            ui, uio = steps.send(uo) if n_load else next(steps)
        except StopIteration:
            break
        uo = await clock(ui, uio)
        n_load += 1
    dut._log.info(f"loaded {len(image['machines'])} machine(s) in {n_load} clocks")

    host = image.get("host")
    hmask = ((1 << host["stb"]) | (1 << host["din"])) if host else 0
    rx_live = {}
    session = _host_session(image, rx_live) if host else None
    started, rx = False, {}
    trace = {label: [] for label in watch}
    # The uio pads: a pin the chip drives reads back its own level on uio_in,
    # as on silicon (and as the model's shared nets and test_board's FakeTT
    # do). Without this, a program that reads its own uio output back -- the
    # USB receiver's decoded-bit loopback -- would see nothing.
    uio_out, uio_oe = 0, 0
    for t in range(cycles):
        hui = 0
        if session is not None:
            try:
                hui, _ = session.send(uo) if started else next(session)
                started = True
            except StopIteration as e:
                rx, session = e.value or {}, None
        ui, uio = hui, 0
        drive = dict(stim(t)) if stim else {}
        if device:
            drive.update(device(t, uo))         # uo_out after the previous clock
        if drive:
            for pin, v in drive.items():
                if pin < 8 and not (hmask >> pin) & 1:
                    ui = (ui & ~(1 << pin)) | (int(v) << pin)
                elif pin >= 8:
                    uio |= int(v) << (pin - 8)
        uio = (uio & ~uio_oe) | (uio_out & uio_oe)
        uo = await clock(ui, uio)
        uio_out, uio_oe = int(dut.uio_out.value), int(dut.uio_oe.value)
        for label, pin in watch.items():
            if pin < 8:
                trace[label].append((uo >> pin) & 1)
            else:
                b = pin - 8
                trace[label].append((uio_out >> b) & 1 if (uio_oe >> b) & 1 else 1)
    if session is not None and all(n > 0 for n in image.get("host_read", {}).values()):
        dut._log.warning("host session still running when the cycle budget ran out")
    trace["host_rx"] = rx or rx_live
    if os.environ.get("STT_HOST_LOG"):
        dut._log.info(f"host frames (sel, wr, data, rxdata, status): {stt_host.LOG}")
    with open(os.environ["STT_TRACE"], "w") as f:
        json.dump(trace, f)
    dut._log.info(f"recorded {cycles} clocks of {sorted(watch)}")
