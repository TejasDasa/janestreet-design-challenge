"""Run host/tt_board.py, the demo-board adapter, against the chip.

The adapter is MicroPython for the Tiny Tapeout demo board. Here it runs
unmodified under CPython, in a cocotb bridge thread, against FakeTT: a
stand-in for the firmware's `tt` object (ttboard.demoboard.DemoBoard) whose
clock_project_once() is one real clock of tt_um_stt. FakeTT also models the
shared uio pins, and fails the test if the RP and the chip ever drive the
same uio pin in the same clock.

Driven by scripts/stt_build.py --board, with the same variables as
test_load.py: STT_IMAGE, STT_EXAMPLE, STT_CYCLES, STT_TRACE, STT_CLOCK_HZ.
Pins only, so it runs on the gate-level netlist too.

What this does NOT cover: the real firmware's behaviour (its pin and clock
calls are modelled from its source, not run), and the board's electrical
side.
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
from cocotb.task import bridge, resume          # noqa: E402
from cocotb.triggers import Timer               # noqa: E402

import tt_board                                 # noqa: E402


class _Port:
    def __init__(self, value=0):
        self.value = value


class _Project:
    def __init__(self, fake):
        self._fake = fake

    def enable(self):
        self._fake.enabled = True


class _Shuttle:
    def __init__(self, fake):
        self.tt_um_stt = _Project(fake)


class FakeTT:
    """The parts of ttboard's DemoBoard that tt_board.py uses."""

    def __init__(self, dut):
        self.dut = dut
        self.shuttle = _Shuttle(self)
        self.enabled = False
        self.ui_in = _Port()
        self.uio_in = _Port()
        self.uio_oe_pico = _Port()
        self.uo_out = _Port()
        self.uio_out = _Port()          # the uio pin levels, as the RP reads them
        self.rst_n = 1
        self.pwm_hz = None
        self.contention = []
        self.clocks = 0
        self._chip_out = 0
        self._chip_oe = 0

    def reset_project(self, held):
        self.rst_n = 0 if held else 1

    def clock_project_stop(self):
        self.pwm_hz = None

    def clock_project_PWM(self, hz):
        self.pwm_hz = hz
        return hz

    def clock_project_once(self):
        _clock(self)


@resume
async def _clock(f):
    d = f.dut
    rp_oe = f.uio_oe_pico.value & 0xFF
    rp_val = f.uio_in.value & rp_oe
    if rp_oe & f._chip_oe:
        f.contention.append((f.clocks, "before edge", rp_oe, f._chip_oe))
    d.rst_n.value = f.rst_n
    d.ui_in.value = f.ui_in.value & 0xFF
    d.uio_in.value = rp_val | (f._chip_out & f._chip_oe)
    await Timer(5, unit="ns")
    d.clk.value = 1
    await Timer(10, unit="ns")
    d.clk.value = 0
    await Timer(5, unit="ns")
    f.uo_out.value = int(d.uo_out.value)
    f._chip_out = int(d.uio_out.value)
    f._chip_oe = int(d.uio_oe.value)
    if rp_oe & f._chip_oe:
        f.contention.append((f.clocks, "after edge", rp_oe, f._chip_oe))
    f.uio_out.value = rp_val | (f._chip_out & f._chip_oe)
    f.clocks += 1


def _example():
    spec = importlib.util.spec_from_file_location("stt_example", os.environ["STT_EXAMPLE"])
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@cocotb.test()
async def board_adapter_load_and_run(dut):
    with open(os.environ["STT_IMAGE"]) as f:
        image = json.load(f)
    clock_hz = int(float(os.environ.get("STT_CLOCK_HZ", image["clock_hz"])))
    cycles = int(os.environ["STT_CYCLES"])
    design = _example().build(clock_hz)

    dut.ena.value = 1
    dut.clk.value = 0
    dut.rst_n.value = 0
    dut.ui_in.value = 0
    dut.uio_in.value = 0
    await Timer(10, unit="ns")

    fake = FakeTT(dut)

    def on_board():
        b = tt_board.Board(tt=fake)
        n_load = b.load(image)
        trace, rx = b.step_run(cycles, design.get("stimulus"), design.get("watch", {}),
                               device=design.get("device"))
        b.run()
        return n_load, trace, rx

    n_load, trace, rx = await bridge(on_board)()

    assert fake.enabled, "the adapter never selected tt_um_stt"
    assert not fake.contention, f"RP and chip drove the same uio pin: {fake.contention[:5]}"
    assert fake.pwm_hz == image["clock_hz"], f"run() started the clock at {fake.pwm_hz} Hz"
    dut._log.info(f"adapter loaded {len(image['machines'])} machine(s) in {n_load} clocks, "
                  f"no uio contention in {fake.clocks} clocks")
    trace["host_rx"] = rx
    with open(os.environ["STT_TRACE"], "w") as f:
        json.dump(trace, f)
