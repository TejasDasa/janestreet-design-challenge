#!/usr/bin/env bash
# FPGA bring-up only. Builds a fresh eth10 ROM in a scratch directory (the
# tracked rtl2/stt_rom.vh is never touched), runs tb_fpga_eth.v on the whole
# FPGA design at 40 MHz, and judges the recorded TD+/TD- with the 10BASE-T
# receiver in examples/eth10_tx.py.
#
# Needs iverilog and vvp on PATH.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
SRCS="rtl2/stt_fpga_top.v rtl2/stt_loader.v rtl2/stt_hostread.v rtl2/stt_ethfeed.v rtl2/stt_responder.v
      rtl2/tt_um_stt.v rtl2/stt_chip.v rtl2/stt_array.v rtl2/stt_top.v
      rtl2/stt_core.v rtl2/stt_config.v rtl2/stt_imem.v rtl2/stt_iomux.v
      rtl2/stt_fifo.v rtl2/stt_hostbuf.v rtl2/stt_hostport.v
      rtl2/tb/fpga_sim_stubs.v"
python3 scripts/gen_fpga_rom.py --program eth10 --fsys 40e6 -o "$TMP/stt_rom.vh" > /dev/null
iverilog -g2012 -DSTT_NSM=1 -I "$TMP" -I rtl2 -s tb_fpga_eth \
    -P tb_fpga_eth.TRACE="\"$TMP/trace.txt\"" -o "$TMP/sim" rtl2/tb/tb_fpga_eth.v $SRCS
vvp -n "$TMP/sim" | grep -v '^VCD'
python3 - "$TMP/trace.txt" <<'EOF'
import importlib.util, os, sys
sys.path.insert(0, "isa_bench")
os.environ["STT_SCENARIO"] = "frame"
spec = importlib.util.spec_from_file_location("eth", "examples/eth10_tx.py")
eth = importlib.util.module_from_spec(spec); spec.loader.exec_module(eth)
lines = open(sys.argv[1]).read().split()
trace = {"tdp": [int(l[0]) for l in lines], "tdm": [int(l[1]) for l in lines]}
ok, msg = eth.check(trace, 40_000_000)
print(("PASS" if ok else "FAIL") + ": FPGA design, " + msg)
sys.exit(0 if ok else 1)
EOF
echo "OK: tb_fpga_eth"
