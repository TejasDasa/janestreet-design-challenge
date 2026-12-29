"""Run a test module against src/ (RTL) or a gate-level netlist, without make.

For environments where cocotb's Makefile flow cannot find libpython (this
repo's WSL/nix setup is one). CI uses the Makefile; the RTL mode here builds
the same sources, testbench and test module.

    python test/run_local.py                      # test/test.py on src/
    python test/run_local.py --module test_load   # used by scripts/stt_build.py --rtl
    python test/run_local.py --gl NETLIST.v       # test/test.py on a hardened netlist

--gl adds what the template's gate-level flow adds (the PDK's cell and IO
models, -DGL_TEST -DFUNCTIONAL -DSIM; PDK_ROOT must be set) plus
rtl2/cfgmem_ihp16_model.v, the behavioural model of the CFGMEM_IHP16 macro:
its real storage is latches that only behave with back-annotated delays (see
that file). Every other cell is the netlist's own.
"""
import os
import re
import sys

from cocotb_tools.runner import get_runner

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "src")


def arg(flag, default=None):
    return sys.argv[sys.argv.index(flag) + 1] if flag in sys.argv else default


def main():
    module = arg("--module", "test")
    gl = arg("--gl")
    if gl:
        pdk = os.path.join(os.environ["PDK_ROOT"], os.environ.get("PDK", "ihp-sg13cmos5l"))
        pre = os.path.basename(pdk).removeprefix("ihp-")
        ref = os.path.join(pdk, "libs.ref")
        srcs = [os.path.join(ref, f"{pre}_io", "verilog", f"{pre}_io.v"),
                os.path.join(ref, f"{pre}_stdcell", "verilog", f"{pre}_stdcell.v")]
        udp = os.path.join(ref, f"{pre}_stdcell", "verilog", f"{pre}_udp.v")
        if os.path.exists(udp):
            srcs.append(udp)
        srcs += [os.path.join(ROOT, "rtl2", "cfgmem_ihp16_model.v"),
                 os.path.abspath(gl), os.path.join(HERE, "tb.v")]
        defines = {"GL_TEST": 1, "FUNCTIONAL": 1, "SIM": 1}
        build = os.path.join(HERE, "sim_build", "local_gl")
        where = os.path.basename(gl)
    else:
        mk = open(os.path.join(HERE, "Makefile")).read()
        files = re.search(r"^PROJECT_SOURCES = (.+)$", mk, re.M).group(1).split()
        srcs = [os.path.join(SRC, f) for f in files] + [os.path.join(HERE, "tb.v")]
        defines = {}
        build = os.path.join(HERE, "sim_build", "local")
        where = "src/"
    runner = get_runner("icarus")
    runner.build(verilog_sources=srcs, includes=[SRC], hdl_toplevel="tb",
                 build_dir=build, build_args=["-g2012"], defines=defines,
                 timescale=("1ns", "1ps"), always=True)
    xml = runner.test(hdl_toplevel="tb", test_module=module, test_dir=HERE,
                      build_dir=build, timescale=("1ns", "1ps"))
    txt = open(xml).read()
    ok = "<failure" not in txt and "<error" not in txt
    print(f"OK: test/{module}.py passes on {where}" if ok else f"FAIL: test/{module}.py on {where}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
