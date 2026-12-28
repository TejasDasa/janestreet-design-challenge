"""Run test/test.py against src/ without make, for environments where cocotb's
Makefile flow cannot find libpython (this repo's WSL/nix setup is one). CI uses
the Makefile; this builds the same sources, testbench and test module.

    python test/run_local.py                      # test/test.py
    python test/run_local.py --module test_load   # used by scripts/stt_build.py --rtl
"""
import os
import re
import sys

from cocotb_tools.runner import get_runner

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")


def main():
    module = "test"
    if "--module" in sys.argv:
        module = sys.argv[sys.argv.index("--module") + 1]
    mk = open(os.path.join(HERE, "Makefile")).read()
    files = re.search(r"^PROJECT_SOURCES = (.+)$", mk, re.M).group(1).split()
    srcs = [os.path.join(SRC, f) for f in files] + [os.path.join(HERE, "tb.v")]
    build = os.path.join(HERE, "sim_build", "local")
    runner = get_runner("icarus")
    runner.build(verilog_sources=srcs, includes=[SRC], hdl_toplevel="tb",
                 build_dir=build, build_args=["-g2012"], timescale=("1ns", "1ps"),
                 always=True)
    xml = runner.test(hdl_toplevel="tb", test_module=module, test_dir=HERE,
                      build_dir=build, timescale=("1ns", "1ps"))
    txt = open(xml).read()
    ok = "<failure" not in txt and "<error" not in txt
    print(f"OK: test/{module}.py passes on src/" if ok else f"FAIL: test/{module}.py")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
