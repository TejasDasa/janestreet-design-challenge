#!/usr/bin/env bash
# FPGA bring-up only. Runs tb_fpga_bridge.v against three freshly generated
# uart_bridge ROMs, in a scratch directory, so the tracked rtl2/stt_rom.vh is
# never touched:
#
#   115200   fractional periods (P 135, F 162): bytes through, edges on grid
#   1M       fractional periods (P 15, F 160):  bytes through, edges on grid
#   1M-int   --no-frac (P 16):  bytes still through -- a mid-bit sampler
#            tolerates 2.4% -- but the edges must drift past the limit, which
#            is the error SPEC 8.4.1 removes
#
# Needs iverilog and vvp on PATH.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
SRCS="rtl2/stt_fpga_top.v rtl2/stt_loader.v rtl2/stt_hostread.v rtl2/stt_ethfeed.v rtl2/stt_responder.v rtl2/tt_um_stt.v
      rtl2/stt_chip.v rtl2/stt_array.v rtl2/stt_top.v rtl2/stt_core.v
      rtl2/stt_config.v rtl2/stt_imem.v rtl2/stt_iomux.v rtl2/stt_fifo.v
      rtl2/stt_hostbuf.v rtl2/stt_hostport.v rtl2/tb/fpga_sim_stubs.v"
fail=0
run() {
  local name=$1 exact=$2; shift 2
  mkdir -p "$TMP/$name"
  python3 scripts/gen_fpga_rom.py --program uart_bridge --nsm 2 "$@" \
      -o "$TMP/$name/stt_rom.vh" > /dev/null
  iverilog -g2012 -DSTT_NSM=2 -I "$TMP/$name" -I rtl2 \
      -P tb_fpga_bridge.EXPECT_EXACT="$exact" -s tb_fpga_bridge \
      -o "$TMP/$name/sim" rtl2/tb/tb_fpga_bridge.v $SRCS
  echo "== $name ($*)"
  vvp -n "$TMP/$name/sim" | tee "$TMP/$name/log" | grep -v '^VCD\|^\s*$'
  if ! grep -q '^PASS' "$TMP/$name/log"; then fail=1; fi
}
run 115200 1
run 1M     1 --baud 1000000
run 1M-int 0 --baud 1000000 --no-frac
if [ $fail -ne 0 ]; then echo "FAIL: tb_fpga_bridge"; exit 1; fi
echo "OK: tb_fpga_bridge, all three cases"
