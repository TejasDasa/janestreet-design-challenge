"""Run the link test (SPEC 9.1, 8.4.1) through the chip boundary, both cases."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RTL = os.path.abspath(os.path.join(HERE, ".."))
BENCH = os.path.abspath(os.path.join(RTL, "..", "isa_bench"))

os.environ["CHIP"] = "1"

from cocotb_tools.runner import get_runner
from run_tests import TIMESCALE, failures, sources_and_top


def main():
    srcs, top = sources_and_top()
    runner = get_runner("icarus")
    runner.build(
        verilog_sources=srcs, includes=[RTL], hdl_toplevel=top,
        build_dir=os.path.join(RTL, "sim_build_link"),
        build_args=(["-g2012", "-Wall", "-gno-specify"]
                    + (["-DIMEM_MACRO"] if os.environ.get("IMEM") == "cfgmem" else [])),
        timescale=TIMESCALE, always=True,
    )
    bad = []
    for case in ("bridge", "overflow"):
        xml = runner.test(
            hdl_toplevel=top, test_module="test_link", test_dir=HERE,
            build_dir=os.path.join(RTL, "sim_build_link"), timescale=TIMESCALE,
            extra_env={"LINK_CASE": case,
                       "PYTHONPATH": HERE + os.pathsep + BENCH},
            results_xml=f"results_link_{case}.xml",
        )
        bad += failures(xml)
    if bad:
        for name, msg in bad:
            print(f"  FAIL ({name}): {msg}")
        return 1
    print("OK: links and the fractional period agree with the model through the chip boundary")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
