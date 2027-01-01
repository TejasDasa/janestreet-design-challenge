#!/usr/bin/env bash
# FPGA bring-up only. The three SPI configurations the bench uses, each from a
# fresh ROM in a scratch directory (the tracked rtl2/stt_rom.vh is untouched):
#
#   flash     JEDEC ID read against spi_flash_model.v (ours), SCK 244 kHz
#   slow      the same at --sck-div 256 (61 kHz), the first thing to try on a
#             marginal wire
#   loop      no flash: MOSI jumpered to MISO, sending 9F A5 3C 0F, which must
#             come back byte for byte (--spi-loop)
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
      rtl2/tb/spi_flash_model.v rtl2/tb/fpga_sim_stubs.v"
fail=0
run() {
  local name=$1 loop=$2; shift 2
  mkdir -p "$TMP/$name"
  python3 scripts/gen_fpga_rom.py --program spi_flash --nsm 2 "$@" -o "$TMP/$name/stt_rom.vh" > /dev/null
  iverilog -g2012 -DSTT_NSM=2 -I "$TMP/$name" -I rtl2 -s tb_fpga_spi \
      -P tb_fpga_spi.LOOP="$loop" -o "$TMP/$name/sim" rtl2/tb/tb_fpga_spi.v $SRCS
  echo "== $name ($*)"
  vvp -n "$TMP/$name/sim" | tee "$TMP/$name/log" | grep -E "PASS|FAIL" | head -5
  grep -q '^PASS' "$TMP/$name/log" || fail=1
}
run flash 0
run slow  0 --sck-div 256
run loop  1 --spi-send 9F,A5,3C,0F --spi-loop
if [ $fail -ne 0 ]; then echo "FAIL: tb_fpga_spi"; exit 1; fi
echo "OK: tb_fpga_spi, flash, slow and loop"
