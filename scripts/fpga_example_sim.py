#!/usr/bin/env python3
"""Run a kit example on the whole FPGA design in simulation, and judge it with
the example's own check().

FPGA bring-up only. For each scenario: build the example ROM exactly as the
bench will (gen_fpga_rom.py --program example), write the example's stimulus
as one byte of uio-pad levels per clk_sys cycle, run rtl2/tb/tb_fpga_example.v
under Icarus, and call check() on the recorded pins. Inputs the example reads
on ui_in pins must have been moved to uio pins by gen_fpga_rom.FPGA_EXAMPLES;
the latency probe's device under test is stt_responder inside the wrapper.

    python3 scripts/fpga_example_sim.py sniffer --scenario uart_460800
    python3 scripts/fpga_example_sim.py latency_probe
"""
import argparse
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import gen_fpga_rom as G                                     # noqa: E402

SRCS = """rtl2/stt_fpga_top.v rtl2/stt_loader.v rtl2/stt_hostread.v
rtl2/stt_ethfeed.v rtl2/stt_responder.v rtl2/tt_um_stt.v rtl2/stt_chip.v
rtl2/stt_array.v rtl2/stt_top.v rtl2/stt_core.v rtl2/stt_config.v
rtl2/stt_imem.v rtl2/stt_iomux.v rtl2/stt_fifo.v rtl2/stt_hostbuf.v
rtl2/stt_hostport.v rtl2/tb/fpga_sim_stubs.v""".split()
F_SYS = 15.625e6


def run(example, scenario, nsm, tmp):
    rom = os.path.join(tmp, "stt_rom.vh")
    cmd = [sys.executable, os.path.join(HERE, "gen_fpga_rom.py"), "--program",
           "example", "--example", example, "--nsm", str(nsm), "-o", rom]
    if scenario:
        cmd += ["--scenario", scenario]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, cwd=ROOT)

    mod = G.load_example_module(example, F_SYS, scenario)
    design = mod.build(int(F_SYS))
    cycles = design.get("cycles", 5000)
    stim = design.get("stimulus")
    mask = 0
    with open(os.path.join(tmp, "stim.hex"), "w") as f:
        for t in range(cycles):
            v = 0
            for pin, lvl in (stim(t).items() if stim else []):
                if pin >= 8:
                    v |= int(lvl) << (pin - 8)
                    mask |= 1 << (pin - 8)
            f.write(f"{v:02x}\n")
    sim = os.path.join(tmp, "sim")
    subprocess.run(["iverilog", "-g2012", f"-DSTT_NSM={nsm}", "-I", tmp, "-I", "rtl2",
                    "-s", "tb_fpga_example",
                    "-P", f"tb_fpga_example.CYCLES={cycles}",
                    "-P", f"tb_fpga_example.MASK={mask}",
                    "-P", f'tb_fpga_example.STIM="{os.path.join(tmp, "stim.hex")}"',
                    "-P", f'tb_fpga_example.TRACE="{os.path.join(tmp, "trace.txt")}"',
                    "-o", sim, "rtl2/tb/tb_fpga_example.v", *SRCS],
                   check=True, cwd=ROOT)
    subprocess.run(["vvp", "-n", sim], check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
    rows = [line.split() for line in open(os.path.join(tmp, "trace.txt"))]
    uo = [int(a, 16) for a, _ in rows]
    uio = [int(b, 16) for _, b in rows]
    trace = {}
    for label, pin in design.get("watch", {}).items():
        trace[label] = ([(v >> pin) & 1 for v in uo] if pin < 8
                        else [(v >> (pin - 8)) & 1 for v in uio])
    trace["host_rx"] = {}
    return mod.check(trace, int(F_SYS))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("example", choices=sorted(G.FPGA_EXAMPLES))
    ap.add_argument("--scenario", action="append",
                    help="repeatable; default: every scenario the FPGA clock can run")
    ap.add_argument("--nsm", type=int, default=5)
    a = ap.parse_args()
    mod = G.load_example_module(a.example, F_SYS)
    scenarios = a.scenario or G.FPGA_EXAMPLES[a.example].get(
        "sim_scenarios", getattr(mod, "SCENARIOS", [None]))
    ok_all = True
    for sc in scenarios:
        with tempfile.TemporaryDirectory() as tmp:
            ok, msg = run(a.example, sc, a.nsm, tmp)
        print(f"  FPGA design ({a.example}{', ' + sc if sc else ''}): "
              f"{'PASS' if ok else 'FAIL'}  {msg}")
        ok_all &= bool(ok)
    print("OK" if ok_all else "FAIL")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
